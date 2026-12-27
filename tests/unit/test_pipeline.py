"""Unit tests for the offline ingestion pipeline CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from src.config import Settings
from src.generation.llm import MockEmbeddingProvider
from src.ingestion.manifest import AllowlistError, load_manifest
from src.ingestion.pipeline import IngestionPipeline, main
from src.retrieval.store import IndexStore


def _write_manifest(path: Path) -> None:
    payload = {
        "allow_reference_groww": True,
        "allowlist_domains": ["groww.in", "www.groww.in"],
        "schemes": [
            {
                "scheme_id": "hdfc-mid-cap-fund-direct-growth",
                "name": "HDFC Mid Cap Fund Direct Growth",
                "amc": "HDFC Mutual Fund",
                "aliases": ["hdfc mid cap"],
                "factsheet_url": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
                "reference_url": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
            }
        ],
        "sources": [
            {
                "source_id": "groww-hdfc-mid-cap",
                "scheme_id": "hdfc-mid-cap-fund-direct-growth",
                "authority": "REFERENCE",
                "doc_type": "scheme_page",
                "topics": [
                    "expense_ratio",
                    "exit_load",
                    "min_sip",
                    "riskometer",
                    "benchmark",
                ],
                "url": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
                "parser": "html",
                "active": True,
            }
        ],
    }
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")


def _seed_processed(processed_dir: Path, source_id: str = "groww-hdfc-mid-cap") -> str:
    """Minimal Groww-like scheme page covering all FAQ topics."""
    text = """\
Min. for SIP
₹100
Fund size (AUM)
₹1,000 Cr
Expense ratio
0.73%
Rating
5

| Over the past | This fund | Category average |
| --- | --- | --- |
| 1Y | 10% | 9% |

| Name | Sector | Instruments | Assets |
| --- | --- | --- | --- |
| Foo Ltd | Financial | Equity | 5% |

- Min. for 1st investment
  ₹100
- Min. for 2nd investment
  ₹100
- Min. for SIP
  ₹100

Exit load of 1% if redeemed within 1 year.

HDFC Mid Cap Fund Direct Growth is a Mid Cap Mutual Fund Scheme.
The fund is rated Very High risk.
Fund benchmark NIFTY Midcap 150 Total Return Index
The scheme seeks long term capital appreciation.
"""
    dest = processed_dir / source_id
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "content.md").write_text(text, encoding="utf-8")
    meta = {
        "source_id": source_id,
        "scheme_id": "hdfc-mid-cap-fund-direct-growth",
        "scheme_ids": ["hdfc-mid-cap-fund-direct-growth"],
        "authority": "REFERENCE",
        "doc_type": "scheme_page",
        "topics": [
            "expense_ratio",
            "exit_load",
            "min_sip",
            "riskometer",
            "benchmark",
        ],
        "url": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        "parser": "html",
        "title": "HDFC Mid Cap Fund Direct Growth",
        "text_hash": "hash-text-1",
        "content_hash": "hash-content-1",
        "fetched_at": "2026-12-27",
        "content_file": "content.md",
    }
    (dest / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta["content_hash"]


def test_manifest_rejects_third_party_blog_url(tmp_path: Path) -> None:
    manifest_path = tmp_path / "sources.yaml"
    _write_manifest(manifest_path)
    raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    raw["sources"].append(
        {
            "source_id": "evil-blog",
            "scheme_id": "hdfc-mid-cap-fund-direct-growth",
            "authority": "REFERENCE",
            "doc_type": "faq",
            "topics": ["expense_ratio"],
            "url": "https://random-blog.example/hdfc-tips",
            "parser": "html",
            "active": True,
        }
    )
    manifest_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    settings = Settings(_env_file=None, manifest_path=manifest_path)
    with pytest.raises(AllowlistError, match="not allowlisted"):
        load_manifest(settings=settings)


def test_pipeline_skip_fetch_builds_index_and_skips_reembed(tmp_path: Path) -> None:
    manifest_path = tmp_path / "sources.yaml"
    _write_manifest(manifest_path)
    processed_dir = tmp_path / "processed"
    chunks_dir = tmp_path / "chunks"
    index_dir = tmp_path / "index"
    _seed_processed(processed_dir)

    settings = Settings(
        _env_file=None,
        manifest_path=manifest_path,
        processed_data_dir=processed_dir,
        chunks_data_dir=chunks_dir,
        index_dir=index_dir,
        raw_data_dir=tmp_path / "raw",
    )
    embedder = MockEmbeddingProvider(model_name="mock-bge", dimension=16)
    pipeline = IngestionPipeline(settings=settings, embedding_provider=embedder)

    first = pipeline.run(skip_fetch=True, rebuild=True)
    assert first.ok
    assert first.documents == 1
    assert first.chunks >= 5
    assert first.embedded_new == first.chunks
    assert first.embedded_reused == 0

    store = IndexStore(settings=settings, embedding_provider=embedder)
    assert store.counts_match()
    assert store.document_count() == 1
    topics = {t for c in store.list_chunks() for t in c.topics}
    assert {
        "expense_ratio",
        "exit_load",
        "min_sip",
        "riskometer",
        "benchmark",
    }.issubset(topics)
    store.close()

    second = pipeline.run(skip_fetch=True, rebuild=False)
    assert second.ok
    assert second.skipped_unchanged == 1
    assert second.embedded_new == 0
    assert second.embedded_reused == first.chunks


def test_cli_main_skip_fetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest_path = tmp_path / "sources.yaml"
    _write_manifest(manifest_path)
    processed_dir = tmp_path / "processed"
    _seed_processed(processed_dir)

    settings = Settings(
        _env_file=None,
        manifest_path=manifest_path,
        processed_data_dir=processed_dir,
        chunks_data_dir=tmp_path / "chunks",
        index_dir=tmp_path / "index",
        raw_data_dir=tmp_path / "raw",
        embedding_provider="mock",
        embedding_model="mock-bge",
    )
    monkeypatch.setattr("src.ingestion.pipeline.get_settings", lambda: settings)
    monkeypatch.setattr(
        "src.ingestion.pipeline.get_embedding_provider",
        lambda _settings=None: MockEmbeddingProvider(model_name="mock-bge", dimension=16),
    )
    assert main(["--skip-fetch", "--rebuild"]) == 0
