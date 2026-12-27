"""Scheme- and topic-filtered hybrid retrieval (dense + BM25 + RRF).

Hard metadata filters run *before* ranking. Dense similarity alone cannot
separate near-duplicate equity exit-load / min-SIP chunks (~0.98–0.99 cosine).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Sequence

from src.config import Settings, get_settings
from src.generation.llm import EmbeddingProvider, get_embedding_provider
from src.retrieval.store import IndexStore
from src.schemas import QueryRoute, RetrievedChunk, RouteDecision

__all__ = [
    "FILTERABLE_TOPICS",
    "HybridRetriever",
    "OVERVIEW_RRF_PENALTY",
    "RRF_K",
    "RetrievalResult",
    "rrf_fuse",
]

logger = logging.getLogger(__name__)

# Topics that map 1:1 to atomic chunks; overview is never hard-filtered.
FILTERABLE_TOPICS: frozenset[str] = frozenset(
    {
        "expense_ratio",
        "fund_size",
        "exit_load",
        "min_sip",
        "riskometer",
        "benchmark",
    }
)

RRF_K = 60
OVERVIEW_RRF_PENALTY = 0.5


@dataclass(frozen=True)
class RetrievalResult:
    """Outcome of a hybrid search (possibly an abstention signal)."""

    chunks: list[RetrievedChunk] = field(default_factory=list)
    abstain: bool = False
    reason: str | None = None
    topic_pinned: bool = False

    @property
    def top_rrf_score(self) -> float:
        if not self.chunks:
            return 0.0
        return float(self.chunks[0].rrf_score)


@dataclass(frozen=True)
class _SearchScope:
    scheme_id: str | None = None
    topics: tuple[str, ...] | None = None
    general_only: bool = False
    abstain: bool = False
    reason: str | None = None
    topic_pinned: bool = False


class HybridRetriever:
    """Metadata-filtered dense + BM25 fusion over the local index."""

    def __init__(
        self,
        store: IndexStore,
        *,
        settings: Settings | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self.store = store
        self.settings = settings or get_settings()
        self.embedding_provider = embedding_provider or get_embedding_provider(self.settings)

    def search(self, query: str, decision: RouteDecision) -> RetrievalResult:
        """Run scheme → topic → hybrid RRF retrieval for a factual route decision."""
        scope = self._resolve_scope(decision)
        if scope.abstain:
            return RetrievalResult(chunks=[], abstain=True, reason=scope.reason)

        candidates = self.store.list_chunks(
            scheme_id=scope.scheme_id,
            topics=list(scope.topics) if scope.topics else None,
            general_only=scope.general_only,
        )
        if not candidates:
            reason = (
                "empty_general_corpus"
                if scope.general_only
                else "topic_miss"
                if scope.topic_pinned
                else "empty_candidates"
            )
            return RetrievalResult(
                chunks=[],
                abstain=True,
                reason=reason,
                topic_pinned=scope.topic_pinned,
            )

        allowed_ids = {c.chunk_id for c in candidates}
        by_id = {c.chunk_id: c for c in candidates}
        n_results = min(self.settings.retrieval_candidate_k, len(candidates))

        # Topic pin with a single atomic chunk: skip ranking noise.
        if scope.topic_pinned and len(candidates) == 1:
            only = candidates[0]
            retrieved = [
                self._to_retrieved(
                    only,
                    vector_score=1.0,
                    bm25_score=None,
                    rrf_score=1.0,
                )
            ]
            return RetrievalResult(
                chunks=retrieved,
                abstain=False,
                reason=None,
                topic_pinned=True,
            )

        dense_hits = self._dense_search(
            query,
            n_results=n_results,
            scheme_id=scope.scheme_id,
            general_only=scope.general_only,
            allowed_ids=allowed_ids,
        )
        bm25_hits = self._bm25_search(
            query,
            n_results=n_results,
            scheme_id=scope.scheme_id,
            topics=scope.topics,
            general_only=scope.general_only,
            allowed_ids=allowed_ids,
        )

        fused = rrf_fuse(
            dense_ranked=[cid for cid, _ in dense_hits],
            bm25_ranked=[cid for cid, _ in bm25_hits],
            overview_ids={
                cid
                for cid, chunk in by_id.items()
                if "overview" in chunk.topics
            },
        )
        # Exact financial tokens (0.73%, 15 days, index names) must not lose to
        # noisy dense ties inside a 6-chunk scheme pool.
        fused = _prefer_strong_bm25_hit(
            fused,
            bm25_hits,
            min_bm25_score=self.settings.min_bm25_score,
        )

        vector_by_id = {cid: sim for cid, sim in dense_hits}
        bm25_by_id = {cid: score for cid, score in bm25_hits}

        ranked: list[RetrievedChunk] = []
        for chunk_id, rrf_score in fused:
            chunk = by_id.get(chunk_id) or self.store.get_chunk(chunk_id)
            if chunk is None or chunk.chunk_id not in allowed_ids:
                continue
            ranked.append(
                self._to_retrieved(
                    chunk,
                    vector_score=vector_by_id.get(chunk_id),
                    bm25_score=bm25_by_id.get(chunk_id),
                    rrf_score=rrf_score,
                )
            )
            if len(ranked) >= self.settings.retrieval_top_k:
                break

        if not ranked:
            return RetrievalResult(
                chunks=[],
                abstain=True,
                reason="no_ranked_hits",
                topic_pinned=scope.topic_pinned,
            )

        if not self._passes_confidence(ranked, topic_pinned=scope.topic_pinned):
            return RetrievalResult(
                chunks=ranked,
                abstain=True,
                reason="below_confidence",
                topic_pinned=scope.topic_pinned,
            )

        return RetrievalResult(
            chunks=ranked,
            abstain=False,
            reason=None,
            topic_pinned=scope.topic_pinned,
        )

    def _resolve_scope(self, decision: RouteDecision) -> _SearchScope:
        route = decision.route
        if route == QueryRoute.FACTUAL_GENERAL:
            return _SearchScope(general_only=True)

        if route != QueryRoute.FACTUAL_SCHEME:
            return _SearchScope(abstain=True, reason="non_factual_route")

        scheme_ids = [s for s in decision.scheme_ids if s]
        if len(scheme_ids) == 0:
            return _SearchScope(abstain=True, reason="missing_scheme")
        if len(scheme_ids) > 1:
            return _SearchScope(abstain=True, reason="multi_scheme")

        scheme_id = scheme_ids[0]
        topic = decision.topic
        if topic and topic in FILTERABLE_TOPICS:
            return _SearchScope(
                scheme_id=scheme_id,
                topics=(topic,),
                topic_pinned=True,
            )
        return _SearchScope(scheme_id=scheme_id)

    def _dense_search(
        self,
        query: str,
        *,
        n_results: int,
        scheme_id: str | None,
        general_only: bool,
        allowed_ids: set[str],
    ) -> list[tuple[str, float]]:
        """Return ``(chunk_id, cosine_similarity)`` sorted best-first."""
        if n_results <= 0:
            return []
        embedding = self.embedding_provider.embed_queries([query])[0]
        # Request extra rows so topic post-filter still fills n_results.
        raw = self.store.query_dense(
            embedding,
            n_results=max(n_results, min(len(allowed_ids), self.settings.retrieval_candidate_k)),
            scheme_id=scheme_id,
            general_only=general_only,
        )
        out: list[tuple[str, float]] = []
        for chunk_id, distance in raw:
            if chunk_id not in allowed_ids:
                continue
            # Chroma cosine space: distance = 1 - cosine_similarity.
            similarity = max(0.0, 1.0 - float(distance))
            out.append((chunk_id, similarity))
            if len(out) >= n_results:
                break
        return out

    def _bm25_search(
        self,
        query: str,
        *,
        n_results: int,
        scheme_id: str | None,
        topics: Sequence[str] | None,
        general_only: bool,
        allowed_ids: set[str],
    ) -> list[tuple[str, float]]:
        raw = self.store.query_bm25(
            query,
            n_results=max(n_results, len(allowed_ids)),
            scheme_id=scheme_id,
            topics=topics,
            general_only=general_only,
        )
        return [(cid, score) for cid, score in raw if cid in allowed_ids][:n_results]

    def _passes_confidence(
        self,
        ranked: list[RetrievedChunk],
        *,
        topic_pinned: bool,
    ) -> bool:
        if topic_pinned:
            return True
        top = ranked[0]
        if top.vector_score is not None and top.vector_score >= self.settings.min_vector_similarity:
            return True
        if top.bm25_score is not None and top.bm25_score >= self.settings.min_bm25_score:
            return True
        # Permissive default for tiny filtered pools (plan: start permissive).
        return top.rrf_score >= self.settings.min_rrf_score

    @staticmethod
    def _to_retrieved(
        chunk,
        *,
        vector_score: float | None,
        bm25_score: float | None,
        rrf_score: float,
    ) -> RetrievedChunk:
        source_url = chunk.source_url
        fetched_at = chunk.fetched_at
        if not source_url or not fetched_at:
            raise ValueError(
                f"Chunk {chunk.chunk_id!r} is missing source_url/fetched_at required for citations."
            )
        return RetrievedChunk(
            chunk=chunk,
            source_url=source_url,
            fetched_at=fetched_at,
            vector_score=vector_score,
            bm25_score=bm25_score,
            rrf_score=rrf_score,
        )


def rrf_fuse(
    *,
    dense_ranked: Sequence[str],
    bm25_ranked: Sequence[str],
    overview_ids: set[str] | None = None,
    k: int = RRF_K,
    overview_penalty: float = OVERVIEW_RRF_PENALTY,
) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion over dense and BM25 id lists (1-indexed ranks)."""
    scores: dict[str, float] = {}
    for rank, chunk_id in enumerate(dense_ranked, start=1):
        scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    for rank, chunk_id in enumerate(bm25_ranked, start=1):
        scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)

    overview = overview_ids or set()
    if overview and overview_penalty != 1.0:
        for chunk_id in list(scores):
            if chunk_id in overview:
                scores[chunk_id] *= overview_penalty

    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


def _prefer_strong_bm25_hit(
    fused: list[tuple[str, float]],
    bm25_hits: Sequence[tuple[str, float]],
    *,
    min_bm25_score: float,
) -> list[tuple[str, float]]:
    """Promote the top BM25 chunk when its lexical score clears the threshold."""
    if not fused or not bm25_hits:
        return fused
    top_id, top_score = bm25_hits[0]
    if top_score < min_bm25_score:
        return fused
    if fused[0][0] == top_id:
        return fused
    rest = [(cid, score) for cid, score in fused if cid != top_id]
    prior = next((score for cid, score in fused if cid == top_id), 0.0)
    return [(top_id, prior + 1.0), *rest]
