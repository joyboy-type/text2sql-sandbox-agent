from __future__ import annotations

from app.services.semantic_cache import RedisSemanticCache


async def test_semantic_cache_exact_and_paraphrase_hit():
    cache = RedisSemanticCache(
        redis_url="",  # forces deterministic in-memory backend for unit tests
        similarity_threshold=0.75,
        ttl_seconds=60,
    )
    orig_q = "统计各大区已完成订单的总净销售额和订单数"
    cached_payload = {"status": "succeeded", "row_count": 4, "safe_sql": "SELECT ..."}

    # Cold miss
    miss = await cache.get(orig_q)
    assert miss.hit is False

    # Write cache
    backend = await cache.set(orig_q, cached_payload)
    assert backend == "memory"

    # Exact hit
    exact = await cache.get(orig_q)
    assert exact.hit is True
    assert exact.similarity == 1.0
    assert exact.payload == cached_payload
    assert exact.latency_ms < 50.0

    # Paraphrased / near-duplicate semantic hit
    similar = await cache.get("帮我统计一下各大区已完成订单的总净销售额以及订单数")
    assert similar.hit is True
    assert similar.similarity >= 0.75
    assert similar.matched_question == orig_q
    assert similar.payload == cached_payload

    # Unrelated question must miss
    unrelated = await cache.get("查询顺丰和京东物流的发货单数与运费")
    assert unrelated.hit is False

    await cache.close()
