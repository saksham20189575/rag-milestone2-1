"""Offline ingestion CLI: fetch → parse → processed store → chunk → embed → index.

Usage:
  python -m src.ingestion.pipeline
  python -m src.ingestion.pipeline --rebuild
  python -m src.ingestion.pipeline --refresh
  python -m src.ingestion.pipeline --skip-fetch   # reuse processed + raw cache
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from src.config import Settings, get_settings
from src.generation.llm import EmbeddingProvider, get_embedding_provider
from src.ingestion.chunker import chunk_document, write_chunks
from src.ingestion.fetcher import Fetcher
from src.ingestion.manifest import effective_allowlist, load_manifest
from src.ingestion.processed_store import ProcessedStore
from src.retrieval.store import IndexStore, IndexStoreError, promote_staging_index
from src.schemas import DocumentRecord, SourceManifest

__all__ = [
    "IngestionPipeline",
    "PipelineResult",
    "main",
    "run_pipeline",
]

logger = logging.getLogger(__name__)


@dataclass
class PipelineResult:
    """Summary of a completed (or dry) ingestion run."""

    documents: int = 0
    chunks: int = 0
    fetched: int = 0
    reused_cache: int = 0
    skipped_unchanged: int = 0
    rechunked: int = 0
    embedded_new: int = 0
    embedded_reused: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


class IngestionPipeline:
    """Allowlist-enforced offline corpus builder with rebuild-then-swap indexing."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        manifest: SourceManifest | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.manifest = manifest or load_manifest(settings=self.settings)
        self.allowlist = effective_allowlist(self.manifest, self.settings)
        self.embedding_provider = embedding_provider or get_embedding_provider(self.settings)
        self.processed_store = ProcessedStore(settings=self.settings)
        self._scheme_names = {s.scheme_id: s.name for s in self.manifest.schemes}

    def run(
        self,
        *,
        rebuild: bool = False,
        refresh: bool = False,
        skip_fetch: bool = False,
        write_chunk_files: bool = True,
    ) -> PipelineResult:
        """Execute the full offline pipeline into a staging index, then promote."""
        result = PipelineResult()
        live_dir = Path(self.settings.index_dir)
        staging_dir = live_dir.parent / f"{live_dir.name}.staging"
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)

        live_store: IndexStore | None = None
        staging: IndexStore | None = None
        try:
            if live_dir.exists() and (live_dir / "metadata.db").is_file() and not rebuild:
                live_store = IndexStore(
                    settings=self.settings,
                    index_dir=live_dir,
                    embedding_provider=self.embedding_provider,
                )
            staging = IndexStore(
                settings=self.settings,
                index_dir=staging_dir,
                embedding_provider=self.embedding_provider,
            )
            if rebuild:
                staging.clear_all()
            elif live_store is not None and live_store.embedding_model_matches(
                self.embedding_provider.model_name
            ):
                # Seed staging with prior SQLite+embedding cache for incremental reuse.
                self._seed_staging_from_live(live_store, staging)
            else:
                # Missing live index or embedding model changed → full re-embed.
                staging.clear_all()

            today = _today_iso(self.settings.footer_timezone)
            scheme_name_by_source = self._scheme_names

            with Fetcher(allowlist=self.allowlist, settings=self.settings) as fetcher:
                for source in self.manifest.sources:
                    try:
                        self._ingest_source(
                            source_id=source.source_id,
                            source=source,
                            fetcher=fetcher,
                            staging=staging,
                            live_store=live_store,
                            today=today,
                            refresh=refresh,
                            skip_fetch=skip_fetch,
                            write_chunk_files=write_chunk_files,
                            scheme_names=scheme_name_by_source,
                            result=result,
                        )
                    except Exception as exc:  # noqa: BLE001 — collect per-source failures
                        message = f"{source.source_id}: {exc}"
                        logger.exception("Ingestion failed for %s", source.source_id)
                        result.errors.append(message)

            if result.errors:
                raise IndexStoreError(
                    "Ingestion failed for one or more sources; staging index not promoted. "
                    + "; ".join(result.errors)
                )

            # Drop documents that are no longer in the active manifest.
            active_ids = {s.source_id for s in self.manifest.sources}
            for stale_id in list(staging.list_source_ids()):
                if stale_id not in active_ids:
                    staging._conn.execute(
                        "DELETE FROM documents WHERE source_id = ?", (stale_id,)
                    )
                    staging._conn.execute(
                        "DELETE FROM chunks WHERE source_id = ?", (stale_id,)
                    )
                    staging._conn.commit()

            stats = staging.embed_and_index_all(force_reembed=rebuild)
            result.documents = stats["documents"]
            result.chunks = stats["chunks"]
            result.embedded_new = stats["embedded_new"]
            result.embedded_reused = stats["embedded_reused"]

            if not staging.counts_match():
                raise IndexStoreError(
                    "Index count mismatch after build "
                    f"(sqlite={staging.chunk_count()}, chroma={staging.chroma_count()})."
                )

            # Close connections before directory swap.
            if live_store is not None:
                live_store.close()
                live_store = None
            staging.close()
            staging = None

            promote_staging_index(live_dir=live_dir, staging_dir=staging_dir)
            logger.info(
                "Ingestion complete: docs=%s chunks=%s new_embeds=%s reused=%s",
                result.documents,
                result.chunks,
                result.embedded_new,
                result.embedded_reused,
            )
            return result
        except Exception:
            if staging is not None:
                staging.close()
            if live_store is not None:
                live_store.close()
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
            raise

    def _ingest_source(
        self,
        *,
        source_id: str,
        source,
        fetcher: Fetcher,
        staging: IndexStore,
        live_store: IndexStore | None,
        today: str,
        refresh: bool,
        skip_fetch: bool,
        write_chunk_files: bool,
        scheme_names: dict[str, str],
        result: PipelineResult,
    ) -> None:
        existing_hash = staging.get_document_content_hash(source_id)
        if existing_hash is None and live_store is not None:
            existing_hash = live_store.get_document_content_hash(source_id)

        if skip_fetch:
            if not self.processed_store.exists(source_id):
                raise IndexStoreError(
                    f"skip-fetch requires processed document for '{source_id}'."
                )
            processed = self.processed_store.load(source_id)
            content_hash = processed.content_hash
            fetched_at = processed.fetched_at
            from_cache = True
            result.reused_cache += 1
            if (
                existing_hash is not None
                and existing_hash == content_hash
                and staging.list_chunks(source_id=source_id)
            ):
                staging.touch_last_checked(source_id, today)
                result.skipped_unchanged += 1
                logger.info(
                    "Skipping re-chunk/re-embed for unchanged source %s (%s)",
                    source_id,
                    content_hash[:12],
                )
                return
        else:
            fetch = fetcher.fetch(source, use_cache=not refresh)
            if fetch.from_cache:
                result.reused_cache += 1
            else:
                result.fetched += 1
            content_hash = fetch.content_hash
            fetched_at = fetch.fetched_at
            from_cache = fetch.from_cache

            unchanged = (
                existing_hash is not None
                and existing_hash == content_hash
                and staging.list_chunks(source_id=source_id)
            )
            if unchanged:
                staging.touch_last_checked(source_id, today)
                # Ensure processed store still exists for inspection.
                if not self.processed_store.exists(source_id):
                    content = fetcher.read_bytes(fetch)
                    self.processed_store.parse_and_store(source, fetch, content)
                result.skipped_unchanged += 1
                logger.info(
                    "Skipping re-chunk/re-embed for unchanged source %s (%s)",
                    source_id,
                    content_hash[:12],
                )
                return

            content = fetcher.read_bytes(fetch)
            processed = self.processed_store.parse_and_store(source, fetch, content)

        # Chunk from processed store only.
        scheme_name = None
        if processed.scheme_id:
            scheme_name = scheme_names.get(processed.scheme_id)
        chunks = chunk_document(processed, scheme_name=scheme_name)
        if not chunks:
            raise IndexStoreError(f"Chunker produced zero chunks for '{source_id}'.")

        if write_chunk_files:
            write_chunks(chunks, settings=self.settings)

        doc = DocumentRecord(
            source_id=processed.source_id,
            scheme_id=processed.scheme_id,
            authority=processed.authority,
            doc_type=processed.doc_type,
            url=processed.url,
            content_hash=processed.content_hash if skip_fetch else content_hash,
            fetched_at=fetched_at,
            last_checked_at=today,
            document_date=None,
        )
        staging.upsert_document(doc, text_hash=processed.text_hash)
        staging.replace_source_chunks(source_id, chunks)
        result.rechunked += 1
        logger.info(
            "Processed %s (%s chunks, cache=%s)",
            source_id,
            len(chunks),
            from_cache,
        )

    @staticmethod
    def _seed_staging_from_live(live: IndexStore, staging: IndexStore) -> None:
        """Copy SQLite rows (including embedding cache) so unchanged sources skip re-embed."""
        for source_id in live.list_source_ids():
            doc = live.get_document(source_id)
            if doc is None:
                continue
            row = live._conn.execute(
                "SELECT text_hash FROM documents WHERE source_id = ?", (source_id,)
            ).fetchone()
            staging.upsert_document(doc, text_hash=row["text_hash"] if row else None)
            chunks = live.list_chunks(source_id=source_id)
            staging.replace_source_chunks(source_id, chunks)
            for chunk in chunks:
                emb = live._conn.execute(
                    "SELECT embedding, embedding_model, content_hash "
                    "FROM chunk_embeddings WHERE chunk_id = ?",
                    (chunk.chunk_id,),
                ).fetchone()
                if emb is None:
                    continue
                staging._conn.execute(
                    """
                    INSERT INTO chunk_embeddings(
                        chunk_id, embedding, embedding_model, content_hash
                    ) VALUES (?, ?, ?, ?)
                    ON CONFLICT(chunk_id) DO UPDATE SET
                        embedding = excluded.embedding,
                        embedding_model = excluded.embedding_model,
                        content_hash = excluded.content_hash
                    """,
                    (
                        chunk.chunk_id,
                        emb["embedding"],
                        emb["embedding_model"],
                        emb["content_hash"],
                    ),
                )
            staging._conn.commit()
        model = live.get_meta("embedding_model")
        dim = live.get_meta("embedding_dimension")
        if model:
            staging.set_meta("embedding_model", model)
        if dim:
            staging.set_meta("embedding_dimension", dim)


def _today_iso(timezone_name: str) -> str:
    return datetime.now(ZoneInfo(timezone_name)).date().isoformat()


def run_pipeline(
    *,
    rebuild: bool = False,
    refresh: bool = False,
    skip_fetch: bool = False,
    settings: Settings | None = None,
    embedding_provider: EmbeddingProvider | None = None,
) -> PipelineResult:
    pipeline = IngestionPipeline(
        settings=settings,
        embedding_provider=embedding_provider,
    )
    return pipeline.run(
        rebuild=rebuild,
        refresh=refresh,
        skip_fetch=skip_fetch,
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ingest allowlisted mutual-fund sources into SQLite + Chroma + BM25.",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Clear the index and force re-chunk + re-embed of all sources.",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Re-fetch remote URLs instead of using data/raw/ cache.",
    )
    parser.add_argument(
        "--skip-fetch",
        action="store_true",
        help="Skip HTTP fetch; rebuild from existing data/processed/ documents.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if args.skip_fetch and args.refresh:
        logger.error("--skip-fetch and --refresh are mutually exclusive.")
        return 2

    try:
        result = run_pipeline(
            rebuild=args.rebuild,
            refresh=args.refresh,
            skip_fetch=args.skip_fetch,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("Pipeline failed: %s", exc)
        return 1

    print(
        "Ingestion OK — "
        f"documents={result.documents} chunks={result.chunks} "
        f"fetched={result.fetched} cache={result.reused_cache} "
        f"skipped_unchanged={result.skipped_unchanged} "
        f"embedded_new={result.embedded_new} embedded_reused={result.embedded_reused}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
