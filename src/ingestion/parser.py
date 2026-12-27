"""HTML and PDF parsers that preserve financial tables as Markdown."""

from __future__ import annotations

import hashlib
import logging
import re
from io import BytesIO

import pdfplumber
import trafilatura
from bs4 import BeautifulSoup, NavigableString, Tag

from src.schemas import FetchResult, ParsedDocument, ParserType, SourceEntry

__all__ = [
    "ParseError",
    "parse_document",
    "parse_html",
    "parse_pdf",
    "table_to_markdown",
]

logger = logging.getLogger(__name__)

_WS_RE = re.compile(r"[ \t]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


class ParseError(ValueError):
    """Raised when HTML/PDF content cannot be normalized into usable text."""


def parse_document(
    source: SourceEntry,
    fetch: FetchResult,
    content: bytes,
) -> ParsedDocument:
    """Dispatch to the HTML or PDF parser based on the source manifest entry."""
    if source.parser is ParserType.HTML:
        return parse_html(source_id=source.source_id, url=fetch.final_url, content=content)
    if source.parser is ParserType.PDF:
        return parse_pdf(source_id=source.source_id, url=fetch.final_url, content=content)
    raise ParseError(f"Unsupported parser type: {source.parser!r}")


def parse_html(*, source_id: str, url: str, content: bytes) -> ParsedDocument:
    """Strip boilerplate and convert HTML tables to Markdown."""
    html = _decode_html(content)
    soup = BeautifulSoup(html, "html.parser")

    for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
        tag.decompose()

    title = _extract_title(soup)
    markdown_tables = _replace_tables_with_markdown(soup)

    # Prefer trafilatura for main-content extraction; fall back to cleaned soup text.
    extracted = trafilatura.extract(
        html,
        include_tables=True,
        include_comments=False,
        include_links=False,
        favor_recall=True,
        output_format="txt",
    )
    body = (extracted or "").strip()
    if not body:
        body = _visible_text(soup)

    # Ensure table markdown survived extraction (trafilatura may drop complex tables).
    if markdown_tables:
        missing = [t for t in markdown_tables if t.strip() and t.strip() not in body]
        if missing:
            body = body.rstrip() + "\n\n" + "\n\n".join(missing)

    text = _normalize_whitespace(body)
    if len(text) < 40:
        raise ParseError(f"HTML parse for '{source_id}' produced insufficient text.")

    return ParsedDocument(
        source_id=source_id,
        url=url,
        parser=ParserType.HTML,
        text=text,
        title=title,
        text_hash=_text_hash(text),
    )


def parse_pdf(*, source_id: str, url: str, content: bytes) -> ParsedDocument:
    """Extract text and structured tables from SID / KIM / factsheet PDFs."""
    if not content.startswith(b"%PDF"):
        raise ParseError(f"PDF parse for '{source_id}' received non-PDF bytes.")

    pages_out: list[str] = []
    title: str | None = None
    try:
        with pdfplumber.open(BytesIO(content)) as pdf:
            if pdf.metadata:
                raw_title = pdf.metadata.get("Title") or pdf.metadata.get("title")
                if isinstance(raw_title, str) and raw_title.strip():
                    title = raw_title.strip()
            for page_index, page in enumerate(pdf.pages, start=1):
                page_parts: list[str] = []
                tables = page.extract_tables() or []
                for table in tables:
                    md = table_to_markdown(table)
                    if md:
                        page_parts.append(md)
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    page_parts.insert(0, page_text)
                if page_parts:
                    pages_out.append(f"## Page {page_index}\n\n" + "\n\n".join(page_parts))
    except Exception as exc:  # pdfplumber / pdfminer failures
        raise ParseError(f"PDF parse failed for '{source_id}': {exc}") from exc

    text = _normalize_whitespace("\n\n".join(pages_out))
    if len(text) < 40:
        raise ParseError(
            f"PDF parse for '{source_id}' produced insufficient text "
            "(empty, scanned, encrypted, or corrupt)."
        )

    return ParsedDocument(
        source_id=source_id,
        url=url,
        parser=ParserType.PDF,
        text=text,
        title=title,
        text_hash=_text_hash(text),
    )


def table_to_markdown(rows: list[list[str | None]] | None) -> str:
    """Convert a 2D table into a GitHub-flavored Markdown table."""
    if not rows:
        return ""
    cleaned: list[list[str]] = []
    for row in rows:
        if row is None:
            continue
        cells = [_cell_text(c) for c in row]
        if any(cells):
            cleaned.append(cells)
    if not cleaned:
        return ""

    width = max(len(r) for r in cleaned)
    normalized = [r + [""] * (width - len(r)) for r in cleaned]
    header = normalized[0]
    body = normalized[1:] if len(normalized) > 1 else []
    # If the first row looks like data (all numeric-ish) synthesize a header.
    if body and _row_looks_numeric(header):
        body = normalized
        header = [f"Col {i + 1}" for i in range(width)]

    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _replace_tables_with_markdown(soup: BeautifulSoup) -> list[str]:
    rendered: list[str] = []
    for table in list(soup.find_all("table")):
        rows = _html_table_rows(table)
        md = table_to_markdown(rows)
        if not md:
            table.decompose()
            continue
        rendered.append(md)
        replacement = soup.new_string("\n\n" + md + "\n\n")
        table.replace_with(replacement)
    return rendered


def _html_table_rows(table: Tag) -> list[list[str | None]]:
    rows: list[list[str | None]] = []
    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if not cells:
            continue
        rows.append([c.get_text(" ", strip=True) for c in cells])
    return rows


def _visible_text(soup: BeautifulSoup) -> str:
    chunks: list[str] = []
    for element in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "div", "span"]):
        if not isinstance(element, Tag):
            continue
        # Skip nodes that still contain nested block containers to reduce duplication.
        if element.find(["p", "li", "table", "h1", "h2", "h3", "h4"]):
            continue
        text = element.get_text(" ", strip=True)
        if text:
            chunks.append(text)
    if chunks:
        return "\n".join(chunks)
    return soup.get_text("\n", strip=True)


def _extract_title(soup: BeautifulSoup) -> str | None:
    if soup.title and soup.title.string:
        return soup.title.string.strip() or None
    h1 = soup.find("h1")
    if h1:
        text = h1.get_text(" ", strip=True)
        return text or None
    return None


def _decode_html(content: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="replace")


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, NavigableString):
        text = str(value)
    else:
        text = str(value)
    return _WS_RE.sub(" ", text).replace("|", "\\|").strip()


def _row_looks_numeric(row: list[str]) -> bool:
    numericish = 0
    for cell in row:
        compact = cell.replace(",", "").replace("%", "").replace("₹", "").strip()
        if not compact:
            continue
        try:
            float(compact)
            numericish += 1
        except ValueError:
            return False
    return numericish > 0


def _normalize_whitespace(text: str) -> str:
    lines = [_WS_RE.sub(" ", line).rstrip() for line in text.splitlines()]
    joined = "\n".join(lines).strip()
    return _BLANK_LINES_RE.sub("\n\n", joined)


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
