"""Topic-aligned chunking over processed documents only.

Reads cleaned text from ``ProcessedDocument`` / ``ProcessedStore`` — never raw
HTML/PDF under ``data/raw/`` and never live URLs.

Groww ``scheme_page`` docs have no Markdown headings; chunking uses pattern /
block segmentation and emits one atomic chunk per FAQ topic when possible.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from pathlib import Path

from src.config import Settings, get_settings
from src.ingestion.processed_store import ProcessedStore
from src.schemas import ChunkRecord, DocType, ProcessedDocument

__all__ = [
    "ChunkerError",
    "chunk_document",
    "chunk_source",
    "estimate_token_count",
    "write_chunks",
    "write_all_chunks",
]

logger = logging.getLogger(__name__)

# Fallback splitter (non-scheme_page / residual prose).
_FALLBACK_TARGET_TOKENS = 275
_FALLBACK_MIN_TOKENS = 200
_FALLBACK_MAX_TOKENS = 350
_FALLBACK_OVERLAP_TOKENS = 40

_TOPIC_ORDER = (
    "expense_ratio",
    "fund_size",
    "min_sip",
    "exit_load",
    "riskometer",
    "benchmark",
    "overview",
)

_EXPENSE_RE = re.compile(
    r"(?im)^Expense ratio\s*\n\s*([0-9]+(?:\.[0-9]+)?\s*%)"
)
# Scheme-level fund size from the Groww header stats (not AMC Total AUM).
_FUND_SIZE_RE = re.compile(
    r"(?im)^Fund size \(AUM\)\s*\n\s*(₹\s*[0-9,]+(?:\.[0-9]+)?\s*Cr)"
)
# Groww overview prose often incorrectly injects AMC-wide Total AUM here.
_OVERVIEW_AUM_CLAIM_RE = re.compile(
    r"(?i)(?:\.\s*)?The fund currently has an Asset Under Management\s*\(AUM\)\s*of\s*"
    r"₹\s*[0-9,]+(?:\.[0-9]+)?\s*Cr"
)
_MIN_SIP_OVERVIEW_RE = re.compile(
    r"(?im)^Min\. for SIP\s*\n\s*(₹\s*[0-9,]+|Rs\.?\s*[0-9,]+)"
)
_MIN_INVEST_BULLETS_RE = re.compile(
    r"(?is)(- Min\. for 1st investment\s*\n\s*[^\n]+)\s*"
    r"(- Min\. for 2nd investment\s*\n\s*[^\n]+)\s*"
    r"(- Min\. for SIP\s*\n\s*[^\n]+)"
)
_EXIT_LOAD_RE = re.compile(r"(?im)^(Exit load of[^\n.]*\.?)")
_RISK_SENTENCE_RE = re.compile(
    r"(?i)([^.]*\brated\s+(?:Very High|High|Moderately High|Moderate|Low(?: to Moderate)?)"
    r"\s+risk[^.]*(?:\.|$))"
)
_BENCHMARK_RE = re.compile(
    r"(?im)^(Fund benchmark)\s*([^\n]+)$"
)
_NARRATIVE_MIN_SIP_RE = re.compile(
    r"(?i)Minimum SIP Investment is set to\s*(₹\s*[0-9,]+|Rs\.?\s*[0-9,]+)"
    r"(?:\.\s*Minimum Lumpsum Investment is\s*(₹\s*[0-9,]+|Rs\.?\s*[0-9,]+))?"
)
_OBJECTIVE_RE = re.compile(
    r"(?im)^(The scheme\s+(?:seeks?|is seek)[^\n]+)$"
)
_SCHEME_INTRO_RE = re.compile(
    r"(?im)^(.+?\bis a\b.+?Mutual Fund Scheme[^\n]+)$"
)
_ADDRESS_BLOCK_RE = re.compile(
    r"(?im)^(?:- Rank \(total assets\)|- Total AUM|- Date of Incorporation|"
    r"- Launch Date|- Address|- Website)\b.*(?:\n(?!- |\S).*)*"
)

_TABLE_ROW_RE = re.compile(r"^\s*\|")


class ChunkerError(RuntimeError):
    """Raised when a processed document cannot be chunked."""


def estimate_token_count(text: str) -> int:
    """Approximate token count without a model tokenizer (whitespace words)."""
    words = text.split()
    return max(1, len(words)) if text.strip() else 0


def chunk_document(
    document: ProcessedDocument,
    *,
    scheme_name: str | None = None,
) -> list[ChunkRecord]:
    """Chunk a single processed document into topic-aligned ``ChunkRecord``s."""
    if not document.text.strip():
        raise ChunkerError(f"Refusing to chunk empty text for '{document.source_id}'.")

    display_name = scheme_name or _scheme_display_name(document)
    if document.doc_type is DocType.SCHEME_PAGE:
        chunks = _chunk_scheme_page(document, display_name=display_name)
    else:
        chunks = _chunk_fallback(document, display_name=display_name, topic="general")

    if not chunks:
        raise ChunkerError(
            f"No indexable chunks produced for '{document.source_id}' "
            f"(doc_type={document.doc_type})."
        )
    logger.info(
        "Chunked %s into %d chunk(s) (doc_type=%s)",
        document.source_id,
        len(chunks),
        document.doc_type,
    )
    return chunks


def chunk_source(
    source_id: str,
    *,
    store: ProcessedStore | None = None,
    scheme_name: str | None = None,
) -> list[ChunkRecord]:
    """Load ``source_id`` from the processed store and chunk it."""
    processed_store = store or ProcessedStore()
    document = processed_store.load(source_id)
    return chunk_document(document, scheme_name=scheme_name)


def write_chunks(
    chunks: list[ChunkRecord],
    *,
    chunks_dir: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """Persist chunks under ``data/chunks/{source_id}/`` for inspection.

    Layout per source:
      ``data/chunks/{source_id}/index.json`` — metadata for all chunks
      ``data/chunks/{source_id}/{topic}-{nn}.md`` — one file per chunk body
    """
    if not chunks:
        raise ChunkerError("Cannot write an empty chunk list.")

    source_id = chunks[0].source_id
    if any(c.source_id != source_id for c in chunks):
        raise ChunkerError("write_chunks expects chunks from a single source_id.")

    cfg = settings or get_settings()
    root = Path(chunks_dir) if chunks_dir is not None else Path(cfg.chunks_data_dir)
    dest = root / source_id
    dest.mkdir(parents=True, exist_ok=True)

    # Clear previous .md / index for this source so stale topics do not linger.
    for stale in dest.glob("*.md"):
        stale.unlink()
    index_path = dest / "index.json"
    if index_path.is_file():
        index_path.unlink()

    index_rows: list[dict[str, object]] = []
    for chunk in chunks:
        # chunk_id looks like ``groww-hdfc-mid-cap#expense_ratio-01``
        suffix = chunk.chunk_id.split("#", 1)[-1]
        md_name = f"{suffix}.md"
        (dest / md_name).write_text(chunk.content + "\n", encoding="utf-8")
        index_rows.append(
            {
                "chunk_id": chunk.chunk_id,
                "file": md_name,
                "source_id": chunk.source_id,
                "scheme_id": chunk.scheme_id,
                "section_title": chunk.section_title,
                "topics": list(chunk.topics),
                "authority": chunk.authority.value if chunk.authority else None,
                "source_url": chunk.source_url,
                "fetched_at": chunk.fetched_at,
                "token_count": chunk.token_count,
            }
        )

    index_path.write_text(
        json.dumps(
            {"source_id": source_id, "chunk_count": len(chunks), "chunks": index_rows},
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    logger.info("Wrote %d chunk file(s) under %s", len(chunks), dest)
    return dest


def write_all_chunks(
    *,
    store: ProcessedStore | None = None,
    chunks_dir: Path | None = None,
    settings: Settings | None = None,
) -> dict[str, Path]:
    """Chunk every processed source and write browsable files under ``data/chunks/``."""
    processed_store = store or ProcessedStore(settings=settings)
    written: dict[str, Path] = {}
    for source_id in processed_store.list_source_ids():
        chunks = chunk_source(source_id, store=processed_store)
        written[source_id] = write_chunks(
            chunks, chunks_dir=chunks_dir, settings=settings
        )
    return written


# ---------------------------------------------------------------------------
# Scheme-page path
# ---------------------------------------------------------------------------


def _chunk_scheme_page(
    document: ProcessedDocument,
    *,
    display_name: str,
) -> list[ChunkRecord]:
    cleaned = _prepare_scheme_page_text(document.text)
    extracted = _extract_scheme_topics(cleaned)

    # Prefer meta.topics order when present; always allow overview as optional.
    preferred = [t for t in document.topics if t in extracted]
    for topic in _TOPIC_ORDER:
        if topic not in preferred and topic in extracted:
            preferred.append(topic)

    records: list[ChunkRecord] = []
    for index, topic in enumerate(preferred, start=1):
        body = extracted[topic]
        if not body.strip():
            continue
        records.append(
            _build_chunk(
                document,
                display_name=display_name,
                topic=topic,
                body=body,
                index=index,
            )
        )
    return records


def _prepare_scheme_page_text(text: str) -> str:
    """Drop performance/holdings/peer tables, address blocks, and duplicates."""
    without_tables = _drop_noise_tables(text)
    without_address = _ADDRESS_BLOCK_RE.sub("", without_tables)
    # Optional normalize: glued "Fund benchmarkNIFTY..." → "Fund benchmark NIFTY..."
    normalized = re.sub(
        r"(?i)(Fund benchmark)(?=\S)",
        r"\1 ",
        without_address,
    )
    return _dedupe_paragraphs(normalized)


def _drop_noise_tables(text: str) -> str:
    lines = text.splitlines()
    kept: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if _TABLE_ROW_RE.match(line):
            table_lines: list[str] = []
            while i < len(lines) and (
                _TABLE_ROW_RE.match(lines[i]) or not lines[i].strip()
            ):
                if lines[i].strip():
                    table_lines.append(lines[i])
                i += 1
            table_text = "\n".join(table_lines)
            if _is_drop_table(table_text):
                continue
            kept.extend(table_lines)
            kept.append("")
            continue
        kept.append(line)
        i += 1
    return "\n".join(kept)


def _is_drop_table(table_text: str) -> bool:
    lower = table_text.lower()
    header = table_text.splitlines()[0].lower() if table_text.strip() else ""
    if "over the past" in header:
        return True
    if "instruments" in header and "assets" in header:
        return True
    if "fund returns" in lower or "category average" in lower:
        return True
    if "to compare" in lower or "fund size(cr)" in lower or "fund size (cr)" in lower:
        return True
    return False


def _dedupe_paragraphs(text: str) -> str:
    """Keep the first copy of near-duplicate blocks (trailing Groww duplicate half)."""
    parts = re.split(r"\n{2,}", text)
    seen: set[str] = set()
    unique: list[str] = []
    for part in parts:
        key = _normalize_fingerprint(part)
        if not key:
            continue
        if key in seen:
            continue
        seen.add(key)
        unique.append(part.strip())
    return "\n\n".join(unique)


def _normalize_fingerprint(text: str) -> str:
    collapsed = re.sub(r"\s+", " ", text).strip().lower()
    collapsed = collapsed.replace(" | ", "|")
    return collapsed


def _extract_scheme_topics(text: str) -> dict[str, str]:
    topics: dict[str, str] = {}

    expense = _EXPENSE_RE.search(text)
    if expense:
        topics["expense_ratio"] = f"Expense ratio\n{expense.group(1).strip()}"

    fund_size = _FUND_SIZE_RE.search(text)
    fund_size_value: str | None = None
    if fund_size:
        fund_size_value = fund_size.group(1).strip()
        topics["fund_size"] = f"Fund size (AUM)\n{fund_size_value}"

    min_parts: list[str] = []
    overview_sip = _MIN_SIP_OVERVIEW_RE.search(text)
    if overview_sip:
        min_parts.append(f"Min. for SIP\n{overview_sip.group(1).strip()}")
    bullets = _MIN_INVEST_BULLETS_RE.search(text)
    if bullets:
        min_parts.append(
            "\n".join(g.strip() for g in bullets.groups())
        )
    narrative_sip = _NARRATIVE_MIN_SIP_RE.search(text)
    if narrative_sip:
        min_parts.append(narrative_sip.group(0).strip().rstrip(".") + ".")
    if min_parts:
        topics["min_sip"] = "\n".join(_unique_keep_order(min_parts))

    exit_match = _EXIT_LOAD_RE.search(text)
    if exit_match:
        sentence = exit_match.group(1).strip()
        if not sentence.endswith("."):
            sentence += "."
        topics["exit_load"] = sentence

    risk_match = _RISK_SENTENCE_RE.search(text)
    if risk_match:
        sentence = risk_match.group(1).strip()
        if not sentence.endswith("."):
            sentence += "."
        topics["riskometer"] = sentence

    bench_match = _BENCHMARK_RE.search(text)
    if bench_match:
        label = bench_match.group(1).strip()
        value = bench_match.group(2).strip()
        topics["benchmark"] = f"{label} {value}".strip()

    overview_parts: list[str] = []
    intro = _SCHEME_INTRO_RE.search(text)
    if intro:
        overview_parts.append(
            _sanitize_overview_aum(intro.group(1).strip(), fund_size_value)
        )
    objective = _OBJECTIVE_RE.search(text)
    if objective:
        overview_parts.append(objective.group(1).strip())
    if overview_parts:
        # Strip return figures if any slipped into the intro sentence.
        cleaned_overview = [
            p for p in overview_parts if not re.search(r"(?i)\breturn[s]?\b", p)
        ]
        if cleaned_overview:
            topics["overview"] = "\n".join(cleaned_overview)

    return topics


def _sanitize_overview_aum(text: str, fund_size_value: str | None) -> str:
    """Replace AMC-wide Total AUM claims with scheme fund size, or drop them.

    Groww scheme pages embed HDFC AMC's aggregate AUM in the overview sentence.
    Prefer the header ``Fund size (AUM)`` value when available.
    """
    if not _OVERVIEW_AUM_CLAIM_RE.search(text):
        return text
    if fund_size_value:
        replacement = (
            f". The fund currently has an Asset Under Management (AUM) of "
            f"{fund_size_value}"
        )
        cleaned = _OVERVIEW_AUM_CLAIM_RE.sub(replacement, text, count=1)
    else:
        cleaned = _OVERVIEW_AUM_CLAIM_RE.sub("", text, count=1)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    cleaned = re.sub(r"\s+\.", ".", cleaned)
    return cleaned


# ---------------------------------------------------------------------------
# Fallback path (general / FAQ / how-to docs)
# ---------------------------------------------------------------------------


def _chunk_fallback(
    document: ProcessedDocument,
    *,
    display_name: str,
    topic: str,
) -> list[ChunkRecord]:
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", document.text) if p.strip()]
    if not paragraphs:
        return []

    windows = _window_paragraphs(
        paragraphs,
        target_tokens=_FALLBACK_TARGET_TOKENS,
        max_tokens=_FALLBACK_MAX_TOKENS,
        overlap_tokens=_FALLBACK_OVERLAP_TOKENS,
    )
    records: list[ChunkRecord] = []
    for index, body in enumerate(windows, start=1):
        records.append(
            _build_chunk(
                document,
                display_name=display_name,
                topic=topic,
                body=body,
                index=index,
            )
        )
    return records


def _window_paragraphs(
    paragraphs: list[str],
    *,
    target_tokens: int,
    max_tokens: int,
    overlap_tokens: int,
) -> list[str]:
    """Pack paragraphs into ~200–350 token windows with overlap."""
    windows: list[str] = []
    current: list[str] = []
    current_tokens = 0

    def flush() -> None:
        nonlocal current, current_tokens
        if current:
            windows.append("\n\n".join(current))
            if overlap_tokens > 0 and current:
                # Keep a trailing overlap slice of paragraphs.
                overlap: list[str] = []
                overlap_count = 0
                for para in reversed(current):
                    para_tokens = estimate_token_count(para)
                    if overlap and overlap_count + para_tokens > overlap_tokens:
                        break
                    overlap.insert(0, para)
                    overlap_count += para_tokens
                current = overlap
                current_tokens = sum(estimate_token_count(p) for p in current)
            else:
                current = []
                current_tokens = 0

    for para in paragraphs:
        para_tokens = estimate_token_count(para)
        # Keep Markdown tables intact: never split mid-table; oversized tables
        # become their own window with the header preserved as the full block.
        if current and current_tokens + para_tokens > max_tokens:
            flush()
        current.append(para)
        current_tokens += para_tokens
        if current_tokens >= target_tokens:
            flush()

    if current:
        # Avoid emitting a tiny trailing window when possible by merging back.
        if (
            windows
            and estimate_token_count(windows[-1]) + current_tokens <= max_tokens
            and current_tokens < _FALLBACK_MIN_TOKENS
        ):
            windows[-1] = windows[-1] + "\n\n" + "\n\n".join(current)
        else:
            windows.append("\n\n".join(current))
    return windows


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _build_chunk(
    document: ProcessedDocument,
    *,
    display_name: str,
    topic: str,
    body: str,
    index: int,
) -> ChunkRecord:
    header = (
        f"[Scheme: {display_name} | Source: {document.authority.value} | Topic: {topic}]"
    )
    content = f"{header}\n{body.strip()}"
    token_count = estimate_token_count(content)
    chunk_id = f"{document.source_id}#{topic}-{index:02d}"
    return ChunkRecord(
        chunk_id=chunk_id,
        source_id=document.source_id,
        scheme_id=document.scheme_id,
        section_title=topic,
        topics=[topic],
        content=content,
        token_count=token_count,
        authority=document.authority,
        source_url=document.url,
        fetched_at=document.fetched_at,
    )


def _scheme_display_name(document: ProcessedDocument) -> str:
    if document.title:
        return document.title.split(" - ")[0].strip()
    if document.scheme_id:
        return document.scheme_id.replace("-", " ").title()
    return document.source_id


def _unique_keep_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = _normalize_fingerprint(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out
