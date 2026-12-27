"""Offline corpus ingestion and indexing pipeline."""

from src.ingestion.chunker import (
    ChunkerError,
    chunk_document,
    chunk_source,
    write_all_chunks,
    write_chunks,
)
from src.ingestion.fetcher import Fetcher, FetchError, content_sha256
from src.ingestion.manifest import AllowlistError, ManifestError, load_manifest
from src.ingestion.parser import ParseError, parse_document, parse_html, parse_pdf
from src.ingestion.processed_store import (
    ProcessedStore,
    ProcessedStoreError,
    build_processed_document,
)

# Note: do not import ``pipeline`` here — it is the ``python -m`` CLI entrypoint
# and an eager package import triggers a RuntimeWarning under runpy.

__all__ = [
    "AllowlistError",
    "ChunkerError",
    "FetchError",
    "Fetcher",
    "ManifestError",
    "ParseError",
    "ProcessedStore",
    "ProcessedStoreError",
    "build_processed_document",
    "chunk_document",
    "chunk_source",
    "content_sha256",
    "load_manifest",
    "parse_document",
    "parse_html",
    "parse_pdf",
    "write_all_chunks",
    "write_chunks",
]
