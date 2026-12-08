from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Callable, Protocol

from app.services.schema_catalog import (
    ENUM_VALUE_ALIASES,
    GoldenSQLExample,
    SchemaCatalog,
)

try:
    import tiktoken
except ImportError:  # pragma: no cover
    tiktoken = None  # type: ignore[assignment]

_TOKEN_FALLBACK_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]|[^\sA-Za-z0-9_\u4e00-\u9fff]")
_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]+")

_TIKTOKEN_ENC = None
_TIKTOKEN_FAILED = False


def count_tokens(text: str) -> int:
    """Count prompt tokens via tiktoken cl100k_base with offline fallback."""
    global _TIKTOKEN_ENC, _TIKTOKEN_FAILED
    if not text:
        return 0
    if tiktoken is not None and not _TIKTOKEN_FAILED:
        try:
            if _TIKTOKEN_ENC is None:
                _TIKTOKEN_ENC = tiktoken.get_encoding("cl100k_base")
            return len(_TIKTOKEN_ENC.encode(text))
        except Exception:
            _TIKTOKEN_FAILED = True
    return len(_TOKEN_FALLBACK_RE.findall(text))


def _tokenize_bilingual(text: str) -> list[str]:
    """Extract English words, snake_case subwords, and Chinese 1/2/3-grams."""
    lowered = text.lower()
    tokens: list[str] = []

    for word in _WORD_RE.findall(lowered):
        tokens.append(word)
        if "_" in word:
            tokens.extend(part for part in word.split("_") if len(part) >= 2)

    for seq in _CJK_SEQ_RE.findall(lowered):
        n = len(seq)
        for i in range(n):
            tokens.append(seq[i])
            if i + 2 <= n:
                tokens.append(seq[i : i + 2])
            if i + 3 <= n:
                tokens.append(seq[i : i + 3])
    return tokens


class EmbeddingProvider(Protocol):
    """Pluggable embedding protocol (local vectorizer or remote BGE/OpenAI API)."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class LocalHybridEmbedder:
    """Deterministic TF-IDF hashed dense embedder for fast offline/CI vector search."""

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim
        self._idf: dict[str, float] = {}

    def _hash_bucket(self, token: str) -> tuple[int, float]:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "little")
        idx = val % self.dim
        sign = 1.0 if ((val >> 16) & 1) == 0 else -1.0
        return idx, sign

    def _vectorize(self, text: str) -> list[float]:
        tokens = _tokenize_bilingual(text)
        if not tokens:
            return [0.0] * self.dim
        tf = Counter(tokens)
        vec = [0.0] * self.dim
        for tok, freq in tf.items():
            idx, sign = self._hash_bucket(tok)
            weight = (1.0 + math.log(freq)) * self._idf.get(tok, 1.5)
            # Slightly emphasize multi-char CJK / English words over single CJK chars
            if len(tok) >= 2:
                weight *= 1.35
            vec[idx] += sign * weight
        norm = math.sqrt(sum(x * x for x in vec))
        if norm > 0:
            vec = [x / norm for x in vec]
        return vec

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        df: Counter[str] = Counter()
        for t in texts:
            df.update(set(_tokenize_bilingual(t)))
        n_docs = max(len(texts), 1)
        self._idf = {
            tok: math.log((n_docs + 1.0) / (count + 1.0)) + 1.0
            for tok, count in df.items()
        }
        return [self._vectorize(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vectorize(text)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return float(dot)


@dataclass(frozen=True)
class EnumMatch:
    table: str
    column: str
    matched_term: str
    db_value: str


@dataclass(frozen=True)
class LinkedGoldenSQL:
    id: str
    question: str
    tables: list[str]
    sql: str
    score: float


@dataclass
class SchemaLinkResult:
    question: str
    linked_tables: list[str]
    table_scores: dict[str, float]
    bridge_tables_added: list[str]
    matched_enums: list[EnumMatch]
    golden_sql_examples: list[LinkedGoldenSQL]
    linked_ddl_context: str
    full_ddl_tokens: int
    linked_ddl_tokens: int
    token_reduction_pct: float


class DynamicSchemaLinker:
    """Retrieves Top-K relevant tables, enum value mappings, and Golden SQL few-shots."""

    def __init__(
        self,
        catalog: SchemaCatalog,
        embedder: EmbeddingProvider | None = None,
        token_counter: Callable[[str], int] = count_tokens,
    ) -> None:
        self.catalog = catalog
        self.embedder = embedder or LocalHybridEmbedder()
        self.token_counter = token_counter

        self._table_names: list[str] = sorted(catalog.tables.keys())
        self._table_vectors: dict[str, list[float]] = {}
        self._golden_vectors: list[tuple[GoldenSQLExample, list[float]]] = []
        self._fk_graph: dict[str, set[str]] = {t: set() for t in self._table_names}
        self._full_ddl_text: str = catalog.render_full_ddl(include_enums=True)
        self._full_ddl_tokens: int = self.token_counter(self._full_ddl_text)

        self._build_indices()

    def _build_table_document(self, table_name: str) -> str:
        profile = self.catalog.tables[table_name]
        col_names = " ".join(c["name"] for c in profile.columns)
        enum_parts: list[str] = []
        for col, vals in profile.enum_values.items():
            enum_parts.append(f"{col}: {' '.join(vals)}")
            alias_map = ENUM_VALUE_ALIASES.get(f"{table_name}.{col}", {})
            for canonical, aliases in alias_map.items():
                enum_parts.append(f"{canonical} {' '.join(aliases)}")
        return (
            f"{table_name} {profile.description} "
            f"columns: {col_names} "
            f"values: {' '.join(enum_parts)}"
        )

    def _build_indices(self) -> None:
        # 1. Build undirected FK adjacency graph for bridge-table expansion
        for tbl, profile in self.catalog.tables.items():
            for fk in profile.foreign_keys:
                ref = fk.get("referred_table")
                if ref and ref in self._fk_graph:
                    self._fk_graph[tbl].add(ref)
                    self._fk_graph[ref].add(tbl)

        # 2. Embed table docs + golden SQL docs in shared IDF space
        table_docs = [self._build_table_document(t) for t in self._table_names]
        golden_docs = [
            f"{ex.question} {ex.question_en} {' '.join(ex.tables)}"
            for ex in self.catalog.golden_sqls
        ]
        all_vecs = self.embedder.embed_documents(table_docs + golden_docs)

        for tbl, vec in zip(self._table_names, all_vecs[: len(table_docs)]):
            self._table_vectors[tbl] = vec
        self._golden_vectors = list(
            zip(self.catalog.golden_sqls, all_vecs[len(table_docs) :])
        )

    def _match_enum_values(self, question: str) -> list[EnumMatch]:
        q_lower = question.lower()
        matches: list[EnumMatch] = []
        seen: set[tuple[str, str, str]] = set()
        for col_key, alias_map in ENUM_VALUE_ALIASES.items():
            table, col = col_key.split(".", 1)
            if table not in self.catalog.tables:
                continue
            for db_value, aliases in alias_map.items():
                for term in aliases:
                    if term.lower() in q_lower:
                        sig = (table, col, db_value)
                        if sig not in seen:
                            seen.add(sig)
                            matches.append(
                                EnumMatch(
                                    table=table,
                                    column=col,
                                    matched_term=term,
                                    db_value=db_value,
                                )
                            )
                        break
        return matches

    def _find_single_hop_bridges(self, selected: list[str]) -> list[str]:
        """If two selected tables are disconnected or 2 hops apart via one bridge table, add it."""
        selected_set = set(selected)
        if len(selected_set) < 2:
            return []

        # Check connected components inside selected subgraph
        visited: set[str] = set()
        components: list[set[str]] = []
        for node in selected:
            if node in visited:
                continue
            comp: set[str] = set()
            q: deque[str] = deque([node])
            while q:
                cur = q.popleft()
                if cur in comp:
                    continue
                comp.add(cur)
                for nxt in self._fk_graph.get(cur, set()):
                    if nxt in selected_set and nxt not in comp:
                        q.append(nxt)
            visited |= comp
            components.append(comp)

        if len(components) <= 1:
            return []

        # Look for a single bridge table connecting different components
        bridges: list[str] = []
        for candidate in self._table_names:
            if candidate in selected_set:
                continue
            neighbors = self._fk_graph.get(candidate, set())
            touched_comps = sum(1 for comp in components if neighbors & comp)
            if touched_comps >= 2:
                bridges.append(candidate)
        return bridges

    def link(
        self,
        question: str,
        top_k_tables: int = 4,
        top_k_golden: int = 2,
        enable_fk_bridge: bool = True,
        min_table_score: float = 0.07,
    ) -> SchemaLinkResult:
        q_vec = self.embedder.embed_query(question)

        # 1. Enum alias matching
        enum_matches = self._match_enum_values(question)
        enum_boost_tables = {m.table for m in enum_matches}

        # 2. Retrieve Top-K Golden SQLs
        golden_scored = [
            (ex, cosine_similarity(q_vec, vec))
            for ex, vec in self._golden_vectors
        ]
        golden_scored.sort(key=lambda x: x[1], reverse=True)
        top_golden = [
            LinkedGoldenSQL(
                id=ex.id,
                question=ex.question,
                tables=ex.tables,
                sql=ex.sql,
                score=round(score, 4),
            )
            for ex, score in golden_scored[:top_k_golden]
            if score > 0.05
        ]

        # 3. Score tables: vector similarity + enum match boost + top-1 golden SQL boost
        table_scores: dict[str, float] = {}
        top_golden_tables: set[str] = (
            set(top_golden[0].tables)
            if top_golden and top_golden[0].score >= 0.25
            else set()
        )
        for tbl in self._table_names:
            base = cosine_similarity(q_vec, self._table_vectors[tbl])
            boost = 0.0
            if tbl in enum_boost_tables:
                boost += 0.20
            if tbl in top_golden_tables:
                boost += 0.12
            table_scores[tbl] = round(base + boost, 4)

        ranked_tables = sorted(
            self._table_names, key=lambda t: table_scores[t], reverse=True
        )
        # Apply relevance floor to avoid dragging low-similarity noise tables into prompt
        selected = [
            t for t in ranked_tables[:top_k_tables] if table_scores[t] >= min_table_score
        ]
        if not selected and ranked_tables:
            selected = [ranked_tables[0]]

        # 4. FK bridge expansion (adds at most 1 bridge table if components are disconnected)
        bridge_added: list[str] = []
        if enable_fk_bridge:
            bridges = self._find_single_hop_bridges(selected)
            if bridges:
                # Pick highest-scoring bridge table
                best_bridge = max(bridges, key=lambda t: table_scores[t])
                selected.append(best_bridge)
                bridge_added.append(best_bridge)

        # 5. Render compact linked DDL context & compute token reduction
        ddl_block = self.catalog.render_subset_ddl(selected, include_enums=True)
        enum_lines = [
            f"- '{m.matched_term}' -> {m.table}.{m.column} = '{m.db_value}'"
            for m in enum_matches
            if m.table in selected
        ]
        parts = [ddl_block]
        if enum_lines:
            parts.append("-- Matched Enum Grounding:\n" + "\n".join(enum_lines))
        linked_ddl_context = "\n\n".join(parts)

        linked_tokens = self.token_counter(linked_ddl_context)
        reduction_pct = (
            round((1.0 - linked_tokens / self._full_ddl_tokens) * 100.0, 2)
            if self._full_ddl_tokens > 0
            else 0.0
        )

        return SchemaLinkResult(
            question=question,
            linked_tables=selected,
            table_scores={t: table_scores[t] for t in selected},
            bridge_tables_added=bridge_added,
            matched_enums=enum_matches,
            golden_sql_examples=top_golden,
            linked_ddl_context=linked_ddl_context,
            full_ddl_tokens=self._full_ddl_tokens,
            linked_ddl_tokens=linked_tokens,
            token_reduction_pct=reduction_pct,
        )
