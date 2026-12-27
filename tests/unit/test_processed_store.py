"""Unit tests for the pre-chunking processed document store."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.ingestion.processed_store import (
    ProcessedStore,
    ProcessedStoreError,
    build_processed_document,
)
from src.schemas import (
    DocType,
    FetchResult,
    ParsedDocument,
    ParserType,
    SourceAuthority,
    SourceEntry,
)


def _source(**overrides: object) -> SourceEntry:
    payload: dict[str, object] = {
        "source_id": "groww-hdfc-large-cap",
        "scheme_id": "hdfc-large-cap-fund-direct-growth",
        "authority": SourceAuthority.REFERENCE,
        "doc_type": DocType.SCHEME_PAGE,
        "topics": ["expense_ratio", "exit_load", "min_sip", "riskometer", "benchmark"],
        "url": "https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth",
        "parser": ParserType.HTML,
    }
    payload.update(overrides)
    return SourceEntry.model_validate(payload)


def _fetch(**overrides: object) -> FetchResult:
    payload: dict[str, object] = {
        "source_id": "groww-hdfc-large-cap",
        "url": "https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth",
        "final_url": "https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth",
        "content_type": "html",
        "content_hash": "abc123",
        "fetched_at": "2026-12-27",
        "cache_path": "data/raw/groww-hdfc-large-cap/groww-hdfc-large-cap.html",
        "byte_size": 100,
        "from_cache": True,
    }
    payload.update(overrides)
    return FetchResult.model_validate(payload)


def _parsed(**overrides: object) -> ParsedDocument:
    payload: dict[str, object] = {
        "source_id": "groww-hdfc-large-cap",
        "url": "https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth",
        "parser": ParserType.HTML,
        "text": (
            "Expense ratio\n1.00%\n"
            "Min. for SIP\n₹100\n"
            "Exit load of 1% if redeemed within 1 year\n"
            "rated Very High risk\n"
            "Fund benchmark NIFTY 100 Total Return Index\n"
        ),
        "title": "HDFC Large Cap Fund Direct Growth",
        "text_hash": "texthash1",
    }
    payload.update(overrides)
    return ParsedDocument.model_validate(payload)


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    store = ProcessedStore(processed_dir=tmp_path)
    document = build_processed_document(_source(), _fetch(), _parsed())

    dest = store.save(document)
    assert (dest / "content.md").is_file()
    assert (dest / "meta.json").is_file()
    # Body lives in content.md, not duplicated as the sole JSON field of truth.
    meta_raw = (dest / "meta.json").read_text(encoding="utf-8")
    assert "Expense ratio" not in meta_raw
    assert '"text_hash"' in meta_raw

    loaded = store.load("groww-hdfc-large-cap")
    assert loaded.source_id == "groww-hdfc-large-cap"
    assert loaded.scheme_id == "hdfc-large-cap-fund-direct-growth"
    assert loaded.topics == [
        "expense_ratio",
        "exit_load",
        "min_sip",
        "riskometer",
        "benchmark",
    ]
    assert "1.00%" in loaded.text
    assert "NIFTY 100" in loaded.text
    assert loaded.fetched_at == "2026-12-27"
    assert loaded.content_hash == "abc123"
    assert loaded.text_hash == "texthash1"


def test_parse_and_store_from_html_bytes(tmp_path: Path) -> None:
    html = b"""<!DOCTYPE html>
    <html><head><title>HDFC Large Cap</title></head>
    <body>
      <h1>HDFC Large Cap Fund Direct Growth</h1>
      <p>Expense ratio 1.00%</p>
      <p>Min. for SIP Rs. 100</p>
      <p>Exit load of 1% if redeemed within 1 year</p>
      <p>Riskometer: Very High</p>
      <p>Benchmark: NIFTY 100 Total Return Index</p>
    </body></html>
    """
    store = ProcessedStore(processed_dir=tmp_path)
    document = store.parse_and_store(_source(), _fetch(), html)

    assert store.exists("groww-hdfc-large-cap")
    assert "1.00%" in document.text
    assert document.authority is SourceAuthority.REFERENCE
    assert document.doc_type is DocType.SCHEME_PAGE
    reloaded = store.load("groww-hdfc-large-cap")
    assert reloaded.text_hash == document.text_hash


def test_load_missing_raises(tmp_path: Path) -> None:
    store = ProcessedStore(processed_dir=tmp_path)
    with pytest.raises(ProcessedStoreError, match="missing"):
        store.load("does-not-exist")


def test_refuses_empty_text(tmp_path: Path) -> None:
    store = ProcessedStore(processed_dir=tmp_path)
    document = build_processed_document(_source(), _fetch(), _parsed(text="   "))
    with pytest.raises(ProcessedStoreError, match="empty"):
        store.save(document)


def test_list_source_ids(tmp_path: Path) -> None:
    store = ProcessedStore(processed_dir=tmp_path)
    store.save(build_processed_document(_source(), _fetch(), _parsed()))
    assert store.list_source_ids() == ["groww-hdfc-large-cap"]
