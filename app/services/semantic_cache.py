from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Any

from redis import asyncio as aioredis

from app.services.schema_linker import (
    EmbeddingProvider,
    LocalHybridEmbedder,
    cosine_similarity,
)

_FILLER_RE = re.compile(
    r"(请问|请帮我|帮我|给我|麻烦|一下|以及|please|can you|show me|tell me)",
    re.IGNORECASE,
)

# Slot extraction patterns to prevent dangerous semantic cache collisions
# (e.g. "2025年华东营收" MUST NEVER hit cached "2026年华东营收" or "2025年华北营收")
_YEAR_DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2}(?:-\d{1,2}(?:-\d{1,2})?)?)(?!\d)")
_QUARTER_RE = re.compile(r"(?:(?<![a-z0-9])q[1-4](?![a-z0-9])|第[一二三四1-4]季度)", re.IGNORECASE)
_MONTH_CN_RE = re.compile(r"(?<!\d)(?:1[0-2]|0?[1-9])月")
_TOPN_RE = re.compile(r"(?:top\s*\d+|前\s*\d+)", re.IGNORECASE)

_ENTITY_GROUPS: dict[str, dict[str, tuple[str, ...]]] = {
    "region": {
        "east": ("华东", "east china", "上海", "杭州", "南京"),
        "north": ("华北", "north china", "北京"),
        "south": ("华南", "south china", "深圳", "广州"),
        "west": ("西南", "southwest", "成都"),
        "central": ("华中", "central china", "武汉"),
    },
    "channel": {
        "app": ("app", "客户端"),
        "miniprogram": ("小程序", "miniprogram"),
        "web": ("网页", "官网", "web"),
        "livestream": ("直播", "livestream"),
        "douyin": ("抖音", "douyin"),
        "xiaohongshu": ("小红书", "xiaohongshu"),
        "email": ("邮件", "edm", "email"),
        "searchads": ("搜索广告", "sem", "searchads"),
    },
    "payment": {
        "alipay": ("支付宝", "alipay"),
        "wechat": ("微信支付", "wechatpay"),
        "creditcard": ("信用卡", "creditcard"),
        "banktransfer": ("银行转账", "banktransfer"),
    },
    "carrier": {
        "sf": ("顺丰", "sfexpress"),
        "jd": ("京东物流", "jdlogistics"),
        "yto": ("圆通", "yto"),
        "zto": ("中通", "zto"),
    },
    "status": {
        "completed": ("已完成", "成交", "completed"),
        "refunded": ("已退款", "refunded"),
        "cancelled": ("已取消", "cancelled"),
        "shipped": ("已发货", "shipped"),
    },
    "tier": {
        "vip": ("vip", "黑金"),
        "gold": ("黄金", "金牌", "gold"),
        "silver": ("白银", "银牌", "silver"),
        "regular": ("普通会员", "regular"),
    },
    "metric": {
        "revenue": ("营收", "销售额", "净销售额", "gmv", "收入", "消费额", "revenue", "sales"),
        "refund": ("退款", "退货", "refund"),
        "profit": ("毛利", "利润", "毛利率", "profit", "margin"),
        "roi": ("roi", "投入产出比"),
        "aov": ("客单价", "平均订单", "aov"),
        "shipping_fee": ("运费", "物流费", "shipping_fee"),
        "quantity": ("销量", "件数", "quantity"),
    },
}


def extract_slot_signature(question: str) -> dict[str, list[str]]:
    """Extract critical temporal, numeric, entity, and metric slots for strict cache guarding."""
    q = question.lower()
    slots: dict[str, list[str]] = {}

    dates = sorted(set(_YEAR_DATE_RE.findall(q)))
    if dates:
        slots["dates"] = dates

    quarters = sorted(set(m.lower() for m in _QUARTER_RE.findall(q)))
    if quarters:
        slots["quarters"] = quarters

    months = sorted(set(_MONTH_CN_RE.findall(q)))
    if months:
        slots["months"] = months

    topn = sorted(set(re.sub(r"\s+", "", m.lower()) for m in _TOPN_RE.findall(q)))
    if topn:
        slots["topn"] = topn

    for group_name, mapping in _ENTITY_GROUPS.items():
        matched = sorted(
            canonical
            for canonical, keywords in mapping.items()
            if any(kw in q for kw in keywords)
        )
        if matched:
            slots[group_name] = matched

    return slots


def _normalize_question(question: str) -> str:
    cleaned = _FILLER_RE.sub(" ", question.strip().lower())
    return " ".join(cleaned.split())


@dataclass(frozen=True)
class CacheLookupResult:
    hit: bool
    backend: str  # "redis" | "memory"
    latency_ms: float
    similarity: float = 0.0
    matched_question: str | None = None
    payload: dict[str, Any] | None = None


class _InMemoryTTLStore:
    """Async in-memory TTL store mirroring Redis GET/SETEX/SMEMBERS/SADD/SREM for local tests."""

    def __init__(self) -> None:
        self._kv: dict[str, tuple[str, float]] = {}
        self._sets: dict[str, set[str]] = {}

    async def get(self, key: str) -> str | None:
        item = self._kv.get(key)
        if item is None:
            return None
        val, expires_at = item
        if time.time() > expires_at:
            self._kv.pop(key, None)
            return None
        return val

    async def setex(self, key: str, ttl_s: int, value: str) -> None:
        self._kv[key] = (value, time.time() + ttl_s)

    async def sadd(self, set_key: str, member: str) -> None:
        self._sets.setdefault(set_key, set()).add(member)

    async def srem(self, set_key: str, member: str) -> None:
        if set_key in self._sets:
            self._sets[set_key].discard(member)

    async def smembers(self, set_key: str) -> set[str]:
        return set(self._sets.get(set_key, set()))

    async def close(self) -> None:
        self._kv.clear()
        self._sets.clear()


class RedisSemanticCache:
    """Vector semantic cache backed by Redis db1 (with graceful in-memory fallback).

    Lookup strategy:
    1. O(1) exact normalized-question key lookup.
    2. Vector cosine similarity scan over active cached entries; hits when
       cosine_similarity >= similarity_threshold (default 0.80).
    """

    KEY_PREFIX = "t2sql:semcache:item:"
    INDEX_KEY = "t2sql:semcache:keys"

    def __init__(
        self,
        redis_url: str = "redis://localhost:6379/1",
        embedder: EmbeddingProvider | None = None,
        similarity_threshold: float = 0.80,
        ttl_seconds: int = 3600,
        max_entries: int = 200,
        use_memory_fallback: bool = True,
    ) -> None:
        self.redis_url = redis_url
        self.embedder = embedder or LocalHybridEmbedder(dim=1024)
        self.similarity_threshold = similarity_threshold
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.use_memory_fallback = use_memory_fallback

        self._redis: Any = None
        self._memory = _InMemoryTTLStore()
        self._backend: str = "memory" if not redis_url else "uninitialized"

    async def _get_store(self) -> tuple[Any, str]:
        if self._backend == "redis" and self._redis is not None:
            return self._redis, "redis"
        if self._backend == "memory":
            return self._memory, "memory"

        try:
            client = aioredis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )
            await client.ping()
            self._redis = client
            self._backend = "redis"
            return self._redis, "redis"
        except Exception:
            if not self.use_memory_fallback:
                raise
            self._backend = "memory"
            return self._memory, "memory"

    @classmethod
    def _entry_key(cls, question: str) -> str:
        norm = _normalize_question(question)
        digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]
        return f"{cls.KEY_PREFIX}{digest}"

    async def set(self, question: str, payload: dict[str, Any]) -> str:
        store, backend = await self._get_store()
        key = self._entry_key(question)
        vec = self.embedder.embed_query(_normalize_question(question))
        slots = extract_slot_signature(question)
        record = json.dumps(
            {
                "question": question,
                "vector": vec,
                "slots": slots,
                "payload": payload,
                "created_at": time.time(),
            },
            ensure_ascii=False,
        )
        await store.setex(key, self.ttl_seconds, record)
        await store.sadd(self.INDEX_KEY, key)
        return backend

    async def get(self, question: str) -> CacheLookupResult:
        t0 = time.perf_counter()
        store, backend = await self._get_store()
        q_slots = extract_slot_signature(question)

        # 1. O(1) exact match fast path (still verifies slot signature equality)
        exact_key = self._entry_key(question)
        raw_exact = await store.get(exact_key)
        if raw_exact is not None:
            data = json.loads(raw_exact)
            if data.get("slots", {}) == q_slots:
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return CacheLookupResult(
                    hit=True,
                    backend=backend,
                    latency_ms=elapsed_ms,
                    similarity=1.0,
                    matched_question=data["question"],
                    payload=data["payload"],
                )

        # 2. Vector semantic similarity scan with STRICT slot guard
        q_vec = self.embedder.embed_query(_normalize_question(question))
        keys = list(await store.smembers(self.INDEX_KEY))[: self.max_entries]

        best_sim = -1.0
        best_data: dict[str, Any] | None = None
        for k in keys:
            raw = await store.get(k)
            if raw is None:
                await store.srem(self.INDEX_KEY, k)
                continue
            data = json.loads(raw)
            # Slot Guard: reject any candidate whose year/region/channel/metric slots differ
            if data.get("slots", {}) != q_slots:
                continue
            sim = cosine_similarity(q_vec, data["vector"])
            if sim > best_sim:
                best_sim = sim
                best_data = data

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if best_data is not None and best_sim >= self.similarity_threshold:
            return CacheLookupResult(
                hit=True,
                backend=backend,
                latency_ms=elapsed_ms,
                similarity=round(best_sim, 4),
                matched_question=best_data["question"],
                payload=best_data["payload"],
            )

        return CacheLookupResult(
            hit=False,
            backend=backend,
            latency_ms=elapsed_ms,
            similarity=round(max(best_sim, 0.0), 4),
        )

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None
        await self._memory.close()
