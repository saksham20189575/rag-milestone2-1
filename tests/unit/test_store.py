"""Unit tests for SQLite + Chroma + BM25 index store."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config import Settings
from src.generation.llm import MockEmbeddingProvider
from src.retrieval.store import IndexStore, promote_staging_index, tokenize_for_bm25
from src.schemas import (
    ChunkRecord,
    DocType,
    DocumentRecord,
    SourceAuthority,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, index_dir=tmp_path / "index")


def _doc(source_id: str = "groww-hdfc-mid-cap") -> DocumentRecord:
    return DocumentRecord(
        source_id=source_id,
        scheme_id="hdfc-mid-cap-fund-direct-growth",
        authority=SourceAuthority.REFERENCE,
        doc_type=DocType.SCHEME_PAGE,
        url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        content_hash="abc123",
        fetched_at="2026-12-27",
        last_checked_at="2026-12-27",
    )


def _chunk(
    *,
    chunk_id: str,
    source_id: str = "groww-hdfc-mid-cap",
    scheme_id: str | None = "hdfc-mid-cap-fund-direct-growth",
    topic: str = "expense_ratio",
    body: str = "Expense ratio\n0.73%",
) -> ChunkRecord:
    content = (
        f"[Scheme: HDFC Mid Cap | Source: REFERENCE | Topic: {topic}]\n{body}"
    )
    return ChunkRecord(
        chunk_id=chunk_id,
        source_id=source_id,
        scheme_id=scheme_id,
        section_title=topic,
        topics=[topic],
        content=content,
        token_count=max(1, len(content.split())),
        authority=SourceAuthority.REFERENCE,
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        fetched_at="2026-12-27",
    )


def test_tokenize_keeps_percentages() -> None:
    tokens = tokenize_for_bm25("Expense ratio 0.73% and NIFTY Midcap 150")
    assert "0.73%" in tokens
    assert "nifty" in tokens
    assert "midcap" in tokens


def test_sqlite_roundtrip_and_scheme_filter(tmp_path: Path) -> None:
    embedder = MockEmbeddingProvider(model_name="mock-bge", dimension=16)
    store = IndexStore(
        settings=_settings(tmp_path),
        embedding_provider=embedder,
    )
    store.upsert_document(_doc(), text_hash="text1")
    store.replace_source_chunks(
        "groww-hdfc-mid-cap",
        [
            _chunk(chunk_id="groww-hdfc-mid-cap#expense_ratio-01"),
            _chunk(
                chunk_id="groww-hdfc-mid-cap#exit_load-02",
                topic="exit_load",
                body="Exit load of 1% if redeemed within 1 year.",
            ),
        ],
    )
    other = _doc("groww-hdfc-small-cap")
    other = other.model_copy(
        update={
            "scheme_id": "hdfc-small-cap-fund-direct-growth",
            "url": "https://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth",
            "content_hash": "def456",
        }
    )
    store.upsert_document(other, text_hash="text2")
    store.replace_source_chunks(
        "groww-hdfc-small-cap",
        [
            _chunk(
                chunk_id="groww-hdfc-small-cap#expense_ratio-01",
                source_id="groww-hdfc-small-cap",
                scheme_id="hdfc-small-cap-fund-direct-growth",
                body="Expense ratio\n0.75%",
            )
        ],
    )

    mid = store.list_chunks(scheme_id="hdfc-mid-cap-fund-direct-growth")
    assert len(mid) == 2
    assert all(c.scheme_id == "hdfc-mid-cap-fund-direct-growth" for c in mid)
    assert store.document_count() == 2
    assert store.chunk_count() == 3
    store.close()


def test_embed_and_index_reuses_vectors_on_second_build(tmp_path: Path) -> None:
    embedder = MockEmbeddingProvider(model_name="mock-bge", dimension=16)
    settings = _settings(tmp_path)
    store = IndexStore(settings=settings, embedding_provider=embedder)
    store.upsert_document(_doc(), text_hash="text1")
    # Enough distinct chunks so BM25 IDF is non-zero for rare tokens like ``0.73%``.
    chunks = [
        _chunk(chunk_id="groww-hdfc-mid-cap#expense_ratio-01"),
        _chunk(
            chunk_id="groww-hdfc-mid-cap#exit_load-02",
            topic="exit_load",
            body="Exit load of 1% if redeemed within 1 year.",
        ),
        _chunk(
            chunk_id="groww-hdfc-mid-cap#min_sip-03",
            topic="min_sip",
            body="Min. for SIP\n₹100",
        ),
        _chunk(
            chunk_id="groww-hdfc-mid-cap#riskometer-04",
            topic="riskometer",
            body="The fund is rated Very High risk.",
        ),
        _chunk(
            chunk_id="groww-hdfc-mid-cap#benchmark-05",
            topic="benchmark",
            body="Fund benchmark NIFTY Midcap 150 Total Return Index",
        ),
        _chunk(
            chunk_id="groww-hdfc-mid-cap#overview-06",
            topic="overview",
            body="HDFC Mid Cap Fund Direct Growth is a Mid Cap Mutual Fund Scheme.",
        ),
    ]
    store.replace_source_chunks("groww-hdfc-mid-cap", chunks)

    first = store.embed_and_index_all()
    assert first["embedded_new"] == 6
    assert first["embedded_reused"] == 0
    assert store.counts_match()
    assert store.get_meta("embedding_model") == "mock-bge"
    assert store.get_meta("embedding_dimension") == "16"

    second = store.embed_and_index_all()
    assert second["embedded_new"] == 0
    assert second["embedded_reused"] == 6
    assert store.chroma_count() == 6
    assert len(store.load_bm25().chunk_ids) == 6

    # Exact lexical hit for TER percentage.
    hits = store.query_bm25("0.73%", n_results=2, scheme_id="hdfc-mid-cap-fund-direct-growth")
    assert hits
    assert hits[0][0] == "groww-hdfc-mid-cap#expense_ratio-01"
    assert hits[0][1] > 0
    store.close()


def test_model_switch_forces_reembed(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = IndexStore(
        settings=settings,
        embedding_provider=MockEmbeddingProvider(model_name="mock-a", dimension=16),
    )
    store.upsert_document(_doc(), text_hash="text1")
    store.replace_source_chunks(
        "groww-hdfc-mid-cap",
        [_chunk(chunk_id="groww-hdfc-mid-cap#expense_ratio-01")],
    )
    store.embed_and_index_all()
    store.close()

    store2 = IndexStore(
        settings=settings,
        embedding_provider=MockEmbeddingProvider(model_name="mock-b", dimension=16),
    )
    stats = store2.embed_and_index_all()
    assert stats["embedded_new"] == 1
    assert store2.get_meta("embedding_model") == "mock-b"
    store2.close()


def test_promote_staging_index(tmp_path: Path) -> None:
    live = tmp_path / "index"
    staging = tmp_path / "index.staging"
    staging.mkdir()
    (staging / "marker.txt").write_text("ok", encoding="utf-8")
    live.mkdir()
    (live / "old.txt").write_text("stale", encoding="utf-8")

    promote_staging_index(live_dir=live, staging_dir=staging)
    assert (live / "marker.txt").read_text(encoding="utf-8") == "ok"
    assert not (live / "old.txt").exists()
    assert not staging.exists()
