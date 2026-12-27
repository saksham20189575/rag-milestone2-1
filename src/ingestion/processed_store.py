"""Persist cleaned, RAG-ready documents before chunking.

Pipeline contract:
  raw HTML/PDF (`data/raw/`) → parse → processed store (`data/processed/`) → chunker

The chunker must never read raw HTML/PDF bytes or fetch URLs directly.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from src.config import Settings, get_settings
from src.ingestion.parser import parse_document
from src.schemas import (
    FetchResult,
    ParsedDocument,
    ProcessedDocument,
    SourceEntry,
)

__all__ = [
    "ProcessedStore",
    "ProcessedStoreError",
    "build_processed_document",
]

logger = logging.getLogger(__name__)

_SAFE_SOURCE_ID_RE = re.compile(r"[^a-zA-Z0-9._-]+")
CONTENT_FILENAME = "content.md"
META_FILENAME = "meta.json"


class ProcessedStoreError(RuntimeError):
    """Raised when a processed document cannot be written or loaded."""


def build_processed_document(
    source: SourceEntry,
    fetch: FetchResult,
    parsed: ParsedDocument,
) -> ProcessedDocument:
    """Attach provenance + scheme metadata to a parsed document for storage."""
    if parsed.source_id != source.source_id:
        raise ProcessedStoreError(
            f"Parsed source_id {parsed.source_id!r} does not match "
            f"manifest source_id {source.source_id!r}."
        )
    return ProcessedDocument(
        source_id=source.source_id,
        scheme_id=source.scheme_id,
        scheme_ids=list(source.scheme_ids),
        authority=source.authority,
        doc_type=source.doc_type,
        topics=list(source.topics),
        url=fetch.final_url,
        parser=parsed.parser,
        title=parsed.title,
        text=parsed.text,
        text_hash=parsed.text_hash,
        content_hash=fetch.content_hash,
        fetched_at=fetch.fetched_at,
    )


class ProcessedStore:
    """Save and load cleaned documents under ``data/processed/{source_id}/``."""

    def __init__(
        self,
        *,
        processed_dir: Path | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.processed_dir = (
            Path(processed_dir)
            if processed_dir is not None
            else Path(self.settings.processed_data_dir)
        )

    def source_dir(self, source_id: str) -> Path:
        safe = _SAFE_SOURCE_ID_RE.sub("_", source_id).strip("._") or "source"
        return self.processed_dir / safe

    def save(self, document: ProcessedDocument) -> Path:
        """Write ``content.md`` + ``meta.json``; return the source directory."""
        if not document.text.strip():
            raise ProcessedStoreError(
                f"Refusing to store empty text for '{document.source_id}'."
            )
        dest = self.source_dir(document.source_id)
        dest.mkdir(parents=True, exist_ok=True)

        content_path = dest / CONTENT_FILENAME
        meta_path = dest / META_FILENAME

        content_path.write_text(document.text, encoding="utf-8")
        # Persist metadata without duplicating the full body in JSON.
        meta_payload = document.model_dump(mode="json", exclude={"text"})
        meta_payload["content_file"] = CONTENT_FILENAME
        meta_path.write_text(
            json.dumps(meta_payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        logger.info(
            "Stored processed document %s (%s chars, topics=%s)",
            document.source_id,
            len(document.text),
            document.topics,
        )
        return dest

    def load(self, source_id: str) -> ProcessedDocument:
        """Load a previously stored processed document (chunker input)."""
        dest = self.source_dir(source_id)
        content_path = dest / CONTENT_FILENAME
        meta_path = dest / META_FILENAME
        if not content_path.is_file() or not meta_path.is_file():
            raise ProcessedStoreError(
                f"Processed document missing for '{source_id}' "
                f"(expected {content_path} and {meta_path})."
            )
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("content_file", None)
        text = content_path.read_text(encoding="utf-8")
        if not text.strip():
            raise ProcessedStoreError(f"Processed content is empty for '{source_id}'.")
        meta["text"] = text
        return ProcessedDocument.model_validate(meta)

    def exists(self, source_id: str) -> bool:
        dest = self.source_dir(source_id)
        return (dest / CONTENT_FILENAME).is_file() and (dest / META_FILENAME).is_file()

    def list_source_ids(self) -> list[str]:
        if not self.processed_dir.is_dir():
            return []
        ids: list[str] = []
        for child in sorted(self.processed_dir.iterdir()):
            if child.is_dir() and (child / META_FILENAME).is_file():
                ids.append(child.name)
        return ids

    def parse_and_store(
        self,
        source: SourceEntry,
        fetch: FetchResult,
        content: bytes,
    ) -> ProcessedDocument:
        """Parse raw bytes and persist the cleaned document for later chunking."""
        parsed = parse_document(source, fetch, content)
        document = build_processed_document(source, fetch, parsed)
        self.save(document)
        return document
