#!/usr/bin/env python3
"""Post-ingestion smoke check for the Groww scheme corpus.

Fails loudly when the index is empty, missing a Groww source, or missing any of
the required FAQ topics (expense_ratio, exit_load, min_sip, riskometer, benchmark).

Usage:
  uv run python scripts/smoke_ingest.py
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.config import get_settings
from src.ingestion.manifest import load_manifest
from src.retrieval.store import IndexStore, IndexStoreError

REQUIRED_TOPICS: frozenset[str] = frozenset(
    {
        "expense_ratio",
        "exit_load",
        "min_sip",
        "riskometer",
        "benchmark",
    }
)


def main() -> int:
    settings = get_settings()
    manifest = load_manifest(settings=settings)
    expected_source_ids = sorted(
        s.source_id
        for s in manifest.sources
        if s.active and s.source_id.startswith("groww-")
    )
    if not expected_source_ids:
        print("ERROR: no active Groww sources in data/sources.yaml", file=sys.stderr)
        return 1

    index_dir = Path(settings.index_dir)
    if not index_dir.is_dir() or not (index_dir / "metadata.db").is_file():
        print(f"ERROR: index missing or incomplete at {index_dir}", file=sys.stderr)
        return 1

    store: IndexStore | None = None
    try:
        store = IndexStore(settings=settings, index_dir=index_dir)
        chunk_count = store.chunk_count()
        if chunk_count <= 0:
            print("ERROR: index has zero chunks", file=sys.stderr)
            return 1
        if not store.counts_match():
            raise IndexStoreError(
                f"SQLite/Chroma count mismatch (sqlite={chunk_count}, "
                f"chroma={store.chroma_count()})."
            )

        present_sources = set(store.list_source_ids())
        missing_sources = [sid for sid in expected_source_ids if sid not in present_sources]
        if missing_sources:
            print(
                "ERROR: missing Groww source_ids in index: "
                + ", ".join(missing_sources),
                file=sys.stderr,
            )
            return 1

        topic_failures: list[str] = []
        for source_id in expected_source_ids:
            chunks = store.list_chunks(source_id=source_id)
            found_topics: set[str] = set()
            for chunk in chunks:
                found_topics.update(chunk.topics)
            missing_topics = sorted(REQUIRED_TOPICS - found_topics)
            if missing_topics:
                topic_failures.append(f"{source_id}: missing {', '.join(missing_topics)}")

        if topic_failures:
            print("ERROR: required topic coverage incomplete:", file=sys.stderr)
            for line in topic_failures:
                print(f"  - {line}", file=sys.stderr)
            return 1

        corpus_date = store.corpus_last_updated() or "unknown"
        print(
            "Smoke OK — "
            f"sources={len(expected_source_ids)} chunks={chunk_count} "
            f"corpus_last_updated={corpus_date} "
            f"required_topics={','.join(sorted(REQUIRED_TOPICS))}"
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: smoke check failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    sys.exit(main())
