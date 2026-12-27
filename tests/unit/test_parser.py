"""Unit tests for HTML/PDF parsing and Markdown table preservation."""

from __future__ import annotations

import pytest

from src.ingestion.parser import ParseError, parse_html, parse_pdf, table_to_markdown
from src.schemas import ParserType


def test_parse_html_strips_boilerplate_and_keeps_tables() -> None:
    html = b"""<!DOCTYPE html>
    <html>
      <head><title>HDFC Mid Cap Fund</title>
        <style>.nav{display:none}</style>
        <script>alert('x')</script>
      </head>
      <body>
        <nav>Home | Funds | Login</nav>
        <h1>HDFC Mid Cap Fund Direct Growth</h1>
        <p>Riskometer: Very High</p>
        <p>Minimum SIP: Rs. 100</p>
        <table>
          <tr><th>Plan</th><th>Expense Ratio</th></tr>
          <tr><td>Direct Growth</td><td>0.73%</td></tr>
        </table>
        <p>Exit load: 1% if redeemed within 1 year.</p>
        <footer>Copyright HDFC Mutual Fund</footer>
      </body>
    </html>
    """
    parsed = parse_html(
        source_id="hdfc-mid-cap-scheme-page",
        url="https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct",
        content=html,
    )
    assert parsed.parser is ParserType.HTML
    assert parsed.title == "HDFC Mid Cap Fund"
    assert "0.73%" in parsed.text
    assert "Direct Growth" in parsed.text
    assert "|" in parsed.text  # markdown table markers
    assert "alert(" not in parsed.text
    assert parsed.text_hash


def test_table_to_markdown_renders_header_and_rows() -> None:
    md = table_to_markdown(
        [
            ["Slab", "Exit Load"],
            ["Within 1 year", "1.00%"],
            ["After 1 year", "Nil"],
        ]
    )
    assert md.startswith("| Slab | Exit Load |")
    assert "| Within 1 year | 1.00% |" in md
    assert "| After 1 year | Nil |" in md


def _minimal_pdf_with_text(line: str) -> bytes:
    """Build a tiny one-page PDF containing *line* (Helvetica)."""
    # Escape PDF string delimiters.
    safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n",
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n",
        (
            b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>endobj\n"
        ),
        (
            f"4 0 obj<< /Length {len(stream)} >>stream\n".encode("latin-1")
            + stream
            + b"\nendstream\nendobj\n"
        ),
        b"5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("latin-1"))
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        (
            f"trailer<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("latin-1")
    )
    return bytes(out)


def test_parse_pdf_extracts_text() -> None:
    content = _minimal_pdf_with_text(
        "HDFC Mid Cap Benchmark Nifty Midcap 150 Expense Ratio 0.73%"
    )
    parsed = parse_pdf(
        source_id="hdfc-mid-cap-fund-facts-pdf",
        url="https://files.hdfcfund.com/sample.pdf",
        content=content,
    )
    assert parsed.parser is ParserType.PDF
    assert "Nifty Midcap 150" in parsed.text
    assert "0.73%" in parsed.text


def test_parse_pdf_rejects_non_pdf_bytes() -> None:
    with pytest.raises(ParseError, match="non-PDF"):
        parse_pdf(
            source_id="bad",
            url="https://www.hdfcfund.com/x.pdf",
            content=b"<html>not a pdf</html>",
        )


def test_parse_html_rejects_empty_shell() -> None:
    with pytest.raises(ParseError, match="insufficient text"):
        parse_html(
            source_id="empty",
            url="https://www.hdfcfund.com/empty",
            content=b"<html><body><script>var x=1;</script></body></html>",
        )
