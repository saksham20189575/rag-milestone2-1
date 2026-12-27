"""Unit tests for scheme/topic-filtered hybrid retrieval."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config import Settings
from src.generation.llm import MockEmbeddingProvider
from src.retrieval.retriever import HybridRetriever, rrf_fuse
from src.retrieval.store import IndexStore
from src.schemas import (
    ChunkRecord,
    DocType,
    DocumentRecord,
    QueryRoute,
    RouteDecision,
    SourceAuthority,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        index_dir=tmp_path / "index",
        llm_provider="mock",
        embedding_provider="mock",
        min_vector_similarity=0.01,
        min_bm25_score=0.01,
        min_rrf_score=0.001,
    )


def _doc(source_id: str, scheme_id: str, url: str) -> DocumentRecord:
    return DocumentRecord(
        source_id=source_id,
        scheme_id=scheme_id,
        authority=SourceAuthority.REFERENCE,
        doc_type=DocType.SCHEME_PAGE,
        url=url,
        content_hash=f"hash-{source_id}",
        fetched_at="2026-12-27",
        last_checked_at="2026-12-27",
    )


def _chunk(
    *,
    source_id: str,
    scheme_id: str,
    topic: str,
    body: str,
    scheme_name: str,
    url: str,
    seq: str,
) -> ChunkRecord:
    content = (
        f"[Scheme: {scheme_name} | Source: REFERENCE | Topic: {topic}]\n{body}"
    )
    return ChunkRecord(
        chunk_id=f"{source_id}#{topic}-{seq}",
        source_id=source_id,
        scheme_id=scheme_id,
        section_title=topic,
        topics=[topic],
        content=content,
        token_count=max(1, len(content.split())),
        authority=SourceAuthority.REFERENCE,
        source_url=url,
        fetched_at="2026-12-27",
    )


def _build_corpus(tmp_path: Path) -> tuple[IndexStore, HybridRetriever]:
    settings = _settings(tmp_path)
    embedder = MockEmbeddingProvider(model_name="mock-bge", dimension=32)
    store = IndexStore(settings=settings, embedding_provider=embedder)

    schemes = [
        (
            "groww-hdfc-mid-cap",
            "hdfc-mid-cap-fund-direct-growth",
            "HDFC Mid Cap Fund Direct Growth",
            "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
            {
                "expense_ratio": "Expense ratio\n0.73%",
                "exit_load": "Exit load of 1% if redeemed within 1 year.",
                "min_sip": "Min. for SIP\n₹100",
                "riskometer": "The fund is rated Very High risk.",
                "benchmark": "Fund benchmark NIFTY Midcap 150 Total Return Index",
                "overview": "HDFC Mid Cap Fund Direct Growth is an Equity scheme.",
            },
        ),
        (
            "groww-hdfc-small-cap",
            "hdfc-small-cap-fund-direct-growth",
            "HDFC Small Cap Fund Direct Growth",
            "https://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth",
            {
                "expense_ratio": "Expense ratio\n0.70%",
                "exit_load": "Exit load of 1% if redeemed within 1 year.",
                "min_sip": "Min. for SIP\n₹100",
                "riskometer": "The fund is rated Very High risk.",
                "benchmark": "Fund benchmark NIFTY Smallcap 250 Total Return Index",
                "overview": "HDFC Small Cap Fund Direct Growth is an Equity scheme.",
            },
        ),
        (
            "groww-hdfc-large-cap",
            "hdfc-large-cap-fund-direct-growth",
            "HDFC Large Cap Fund Direct Growth",
            "https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth",
            {
                "expense_ratio": "Expense ratio\n1.00%",
                "exit_load": "Exit load of 1% if redeemed within 1 year.",
                "min_sip": "Min. for SIP\n₹100",
                "riskometer": "The fund is rated Very High risk.",
                "benchmark": "Fund benchmark NIFTY 100 Total Return Index",
                "overview": "HDFC Large Cap Fund Direct Growth is an Equity scheme.",
            },
        ),
        (
            "groww-hdfc-silver-etf-fof",
            "hdfc-silver-etf-fof-direct-growth",
            "HDFC Silver ETF FoF Direct Growth",
            "https://groww.in/mutual-funds/hdfc-silver-etf-fof-direct-growth",
            {
                "expense_ratio": "Expense ratio\n0.27%",
                "exit_load": "Exit load of 1%, if redeemed within 15 days.",
                "min_sip": "Min. for SIP\n₹100",
                "riskometer": "The fund is rated Very High risk.",
                "benchmark": "Fund benchmark Domestic Price of Silver",
                "overview": "HDFC Silver ETF FoF Direct Growth invests in silver ETFs.",
            },
        ),
    ]

    seq_map = {
        "expense_ratio": "01",
        "exit_load": "02",
        "min_sip": "03",
        "riskometer": "04",
        "benchmark": "05",
        "overview": "06",
    }

    for source_id, scheme_id, name, url, topics in schemes:
        store.upsert_document(_doc(source_id, scheme_id, url), text_hash=f"text-{source_id}")
        chunks = [
            _chunk(
                source_id=source_id,
                scheme_id=scheme_id,
                topic=topic,
                body=body,
                scheme_name=name,
                url=url,
                seq=seq_map[topic],
            )
            for topic, body in topics.items()
        ]
        store.replace_source_chunks(source_id, chunks)

    store.embed_and_index_all(force_reembed=True)
    retriever = HybridRetriever(store, settings=settings, embedding_provider=embedder)
    return store, retriever


def test_rrf_fuse_prefers_consensus_and_penalizes_overview() -> None:
    fused = rrf_fuse(
        dense_ranked=["a", "overview", "b"],
        bm25_ranked=["a", "b", "overview"],
        overview_ids={"overview"},
    )
    ids = [cid for cid, _ in fused]
    assert ids[0] == "a"
    assert ids.index("b") < ids.index("overview")


def test_scheme_isolation_for_exit_load(tmp_path: Path) -> None:
    _, retriever = _build_corpus(tmp_path)
    decision = RouteDecision(
        route=QueryRoute.FACTUAL_SCHEME,
        scheme_ids=["hdfc-mid-cap-fund-direct-growth"],
        topic="exit_load",
    )
    result = retriever.search(
        "What is the exit load for HDFC Mid Cap Fund?",
        decision,
    )
    assert not result.abstain
    assert result.chunks
    assert all(
        c.chunk.scheme_id == "hdfc-mid-cap-fund-direct-growth" for c in result.chunks
    )
    assert result.chunks[0].chunk.chunk_id == "groww-hdfc-mid-cap#exit_load-02"
    assert "Small Cap" not in result.chunks[0].chunk.content
    assert "Large Cap" not in result.chunks[0].chunk.content


def test_topic_pin_expense_ratio_not_overview(tmp_path: Path) -> None:
    _, retriever = _build_corpus(tmp_path)
    decision = RouteDecision(
        route=QueryRoute.FACTUAL_SCHEME,
        scheme_ids=["hdfc-mid-cap-fund-direct-growth"],
        topic="expense_ratio",
    )
    result = retriever.search(
        "What is the expense ratio of HDFC Mid Cap?",
        decision,
    )
    assert not result.abstain
    assert len(result.chunks) == 1
    assert result.chunks[0].chunk.chunk_id == "groww-hdfc-mid-cap#expense_ratio-01"
    assert "0.73%" in result.chunks[0].chunk.content


def test_silver_fof_exit_load_fifteen_days(tmp_path: Path) -> None:
    _, retriever = _build_corpus(tmp_path)
    decision = RouteDecision(
        route=QueryRoute.FACTUAL_SCHEME,
        scheme_ids=["hdfc-silver-etf-fof-direct-growth"],
        topic="exit_load",
    )
    result = retriever.search(
        "Exit load for HDFC Silver ETF FoF?",
        decision,
    )
    assert not result.abstain
    text = result.chunks[0].chunk.content
    assert "15 days" in text
    assert "1 year" not in text


def test_bm25_exactness_for_distinctive_tokens(tmp_path: Path) -> None:
    store, retriever = _build_corpus(tmp_path)
    # Unknown topic → search all scheme chunks; distinctive BM25 tokens should win.
    decision = RouteDecision(
        route=QueryRoute.FACTUAL_SCHEME,
        scheme_ids=["hdfc-mid-cap-fund-direct-growth"],
        topic=None,
    )
    result = retriever.search(
        "NIFTY Midcap 150 Total Return Index benchmark",
        decision,
    )
    assert not result.abstain
    assert result.chunks[0].chunk.chunk_id == "groww-hdfc-mid-cap#benchmark-05"

    # Exact TER value is a pure lexical signal (BM25) within the Mid Cap pool.
    ter = retriever.search("expense ratio 0.73%", decision)
    assert not ter.abstain
    assert ter.chunks[0].chunk.chunk_id == "groww-hdfc-mid-cap#expense_ratio-01"
    assert "0.73%" in ter.chunks[0].chunk.content

    # Direct BM25 helper: Silver FoF "15 days" must beat other Silver chunks.
    bm25 = store.query_bm25(
        "15 days",
        n_results=6,
        scheme_id="hdfc-silver-etf-fof-direct-growth",
    )
    assert bm25
    assert bm25[0][0] == "groww-hdfc-silver-etf-fof#exit_load-02"
    assert bm25[0][1] > 0.0


def test_factual_general_empty_corpus_abstains(tmp_path: Path) -> None:
    _, retriever = _build_corpus(tmp_path)
    decision = RouteDecision(route=QueryRoute.FACTUAL_GENERAL, scheme_ids=[], topic="lock_in")
    result = retriever.search("What is the ELSS lock-in period?", decision)
    assert result.abstain
    assert result.reason == "empty_general_corpus"
    assert result.chunks == []


def test_topic_miss_and_multi_scheme_abstain(tmp_path: Path) -> None:
    store, retriever = _build_corpus(tmp_path)

    multi = RouteDecision(
        route=QueryRoute.FACTUAL_SCHEME,
        scheme_ids=[
            "hdfc-mid-cap-fund-direct-growth",
            "hdfc-small-cap-fund-direct-growth",
        ],
        topic="exit_load",
    )
    multi_result = retriever.search("exit load mid vs small", multi)
    assert multi_result.abstain
    assert multi_result.reason == "multi_scheme"

    # Force topic miss: pin expense_ratio after deleting those rows from SQLite.
    store._conn.execute("DELETE FROM chunks WHERE topics_json LIKE '%expense_ratio%'")
    store._conn.commit()
    pinned_missing = RouteDecision(
        route=QueryRoute.FACTUAL_SCHEME,
        scheme_ids=["hdfc-mid-cap-fund-direct-growth"],
        topic="expense_ratio",
    )
    miss_result = retriever.search("expense ratio?", pinned_missing)
    assert miss_result.abstain
    assert miss_result.reason == "topic_miss"
