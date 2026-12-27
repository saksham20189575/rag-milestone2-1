"""Unit tests for topic-aligned chunking of processed Groww scheme pages."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.ingestion.chunker import (
    ChunkerError,
    chunk_document,
    chunk_source,
    estimate_token_count,
)
from src.ingestion.processed_store import ProcessedStore
from src.schemas import (
    DocType,
    ParserType,
    ProcessedDocument,
    SourceAuthority,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PROCESSED_DIR = REPO_ROOT / "data" / "processed"

SCHEME_SOURCE_IDS = [
    "groww-hdfc-mid-cap",
    "groww-hdfc-small-cap",
    "groww-hdfc-large-cap",
    "groww-hdfc-silver-etf-fof",
    "groww-hdfc-multi-cap",
]


def _scheme_doc(**overrides: object) -> ProcessedDocument:
    payload: dict[str, object] = {
        "source_id": "groww-hdfc-mid-cap",
        "scheme_id": "hdfc-mid-cap-fund-direct-growth",
        "scheme_ids": ["hdfc-mid-cap-fund-direct-growth"],
        "authority": SourceAuthority.REFERENCE,
        "doc_type": DocType.SCHEME_PAGE,
        "topics": [
            "expense_ratio",
            "fund_size",
            "exit_load",
            "min_sip",
            "riskometer",
            "benchmark",
        ],
        "url": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        "parser": ParserType.HTML,
        "title": "HDFC Mid Cap Fund Direct Growth - NAV, Mutual Fund Performance",
        "text": "",
        "text_hash": "texthash",
        "content_hash": "contenthash",
        "fetched_at": "2026-12-27",
    }
    payload.update(overrides)
    return ProcessedDocument.model_validate(payload)


SAMPLE_SCHEME_TEXT = """+13.38%
3Y annualised
NAV: 24 Dec '26
₹230.81
Min. for SIP
₹100
Fund size (AUM)
₹1,09,847.79 Cr
Expense ratio
0.73%
Rating
4
| Over the past | Total investment | Would've become | Historic returns | Returns |
|---|---|---|---|---|
| 1 year | ₹60,000 | ₹61,950 | | +3.25% |
| Name | Sector | Instruments | Assets |
|---|---|---|---|
| Repo | Unspecified | Repo | 6.04% |
| The Federal Bank Ltd | Financial | Equity | 4.39% |
- Min. for 1st investment
 ₹100
- Min. for 2nd investment
 ₹100
- Min. for SIP
 ₹100
| Name | 3Y | 5Y | 10Y | All |
|---|---|---|---|---|
| Fund returns | +13.4% | +19.3% | +18.3% | +19.6% |
| Category average (Equity Mid Cap) | +12.0% | +15.5% | +17.5% | +18.2% |
Exit load of 1% if redeemed within 1 year.
from July 1st 2020
If you redeem within one year, returns are taxed at 20%.
| | Name | 1Y | 3Y | Fund Size(Cr) |
|---|---|---|---|---|
| Select Invesco India Mid Cap Fund Direct Growth to compare | Invesco India Mid Cap Fund Direct Growth | +16.93% | +22.88% | 18,790.41 |
HDFC Mid Cap Fund Direct Growth is a Equity Mutual Fund Scheme launched by HDFC Mutual Fund. This scheme was made available to investors on 10 Dec 1999. Chirag Setalvad is the Current Fund Manager of HDFC Mid Cap Fund Direct Growth fund. The fund currently has an Asset Under Management(AUM) of ₹10,01,290 Cr and the Latest NAV as of 24 Dec 2026 is ₹230.81.
The HDFC Mid Cap Fund Direct Growth is rated Very High risk. Minimum SIP Investment is set to ₹100. Minimum Lumpsum Investment is ₹100. Exit load of 1% if redeemed within 1 year.
;
The scheme seeks to provide long-term capital appreciation/income by investing predominantly in Mid-Cap companies.
Fund benchmarkNIFTY Midcap 150 Total Return Index
- Rank (total assets)
 #2 in India
- Total AUM
 ₹10,01,290.28 Cr
- Address
 "HDFC House", 2nd Floor
- Website
 www.camsonline.com

| Over the past | Total investment | Would've become | Historic returns | Returns |
| --- | --- | --- | --- | --- |
| 1 year | ₹60,000 | ₹61,950 | | + 3.25 % |
| Name | Sector | Instruments | Assets |
| --- | --- | --- | --- | --- |
| Repo | Unspecified | Repo | 6.04% |
"""


def test_estimate_token_count() -> None:
    assert estimate_token_count("") == 0
    assert estimate_token_count("one two three") == 3


def test_scheme_page_emits_topic_chunks_and_drops_noise() -> None:
    doc = _scheme_doc(text=SAMPLE_SCHEME_TEXT)
    chunks = chunk_document(doc)

    topics = {c.section_title for c in chunks}
    assert {
        "expense_ratio",
        "fund_size",
        "exit_load",
        "min_sip",
        "riskometer",
        "benchmark",
    } <= topics

    by_topic = {c.section_title: c for c in chunks}
    assert "0.73%" in by_topic["expense_ratio"].content
    assert "₹1,09,847.79 Cr" in by_topic["fund_size"].content
    assert "Fund size (AUM)" in by_topic["fund_size"].content
    assert "Exit load of 1% if redeemed within 1 year." in by_topic["exit_load"].content
    assert "₹100" in by_topic["min_sip"].content
    assert "Very High risk" in by_topic["riskometer"].content
    assert "NIFTY Midcap 150" in by_topic["benchmark"].content

    # Overview must not keep AMC-wide Total AUM; prefer scheme fund size.
    overview = by_topic.get("overview")
    assert overview is not None
    assert "10,01,290" not in overview.content
    assert "₹1,09,847.79 Cr" in overview.content

    # Noise tables must not be indexed.
    joined = "\n".join(c.content for c in chunks)
    assert "Over the past" not in joined
    assert "Instruments" not in joined
    assert "to compare" not in joined
    assert "Fund returns" not in joined
    assert "camsonline.com" not in joined

    # Prefix + provenance from processed meta.
    for chunk in chunks:
        assert chunk.content.startswith(
            "[Scheme: HDFC Mid Cap Fund Direct Growth | Source: REFERENCE | Topic:"
        )
        assert chunk.scheme_id == "hdfc-mid-cap-fund-direct-growth"
        assert chunk.authority is SourceAuthority.REFERENCE
        assert chunk.source_url == doc.url
        assert chunk.fetched_at == "2026-12-27"
        assert chunk.token_count == estimate_token_count(chunk.content)


def test_dedupes_trailing_duplicate_half() -> None:
    doc = _scheme_doc(text=SAMPLE_SCHEME_TEXT)
    chunks = chunk_document(doc)
    exit_chunks = [c for c in chunks if c.section_title == "exit_load"]
    assert len(exit_chunks) == 1
    assert exit_chunks[0].content.count("Exit load of 1%") == 1


def test_silver_etf_exit_load_condition_preserved() -> None:
    text = SAMPLE_SCHEME_TEXT.replace(
        "Exit load of 1% if redeemed within 1 year.",
        "Exit load of 1%, if redeemed within 15 days.",
    ).replace(
        "Fund benchmarkNIFTY Midcap 150 Total Return Index",
        "Fund benchmarkDomestic Price of Silver",
    )
    doc = _scheme_doc(
        source_id="groww-hdfc-silver-etf-fof",
        scheme_id="hdfc-silver-etf-fof-direct-growth",
        title="HDFC Silver ETF FoF Direct Growth - NAV",
        url="https://groww.in/mutual-funds/hdfc-silver-etf-fof-direct-growth",
        text=text,
    )
    chunks = chunk_document(doc)
    exit_chunk = next(c for c in chunks if c.section_title == "exit_load")
    assert "15 days" in exit_chunk.content
    assert "1 year" not in exit_chunk.content


def test_empty_text_raises() -> None:
    doc = _scheme_doc(text="   \n\t  ")
    with pytest.raises(ChunkerError, match="empty"):
        chunk_document(doc)


def test_chunk_empty_after_strip_raises() -> None:
    doc = _scheme_doc(
        text=(
            "| Over the past | Returns |\n"
            "|---|---|\n"
            "| 1 year | +3% |\n"
        )
    )
    with pytest.raises(ChunkerError, match="No indexable chunks"):
        chunk_document(doc)


def test_fallback_chunks_general_doc() -> None:
    paragraphs = [f"Paragraph {i} with enough words to count toward the window." for i in range(40)]
    doc = _scheme_doc(
        source_id="amfi-elss-faq",
        scheme_id=None,
        scheme_ids=[],
        authority=SourceAuthority.AMFI,
        doc_type=DocType.FAQ,
        topics=["elss_lockin"],
        url="https://www.amfiindia.com/investor-corner/elss",
        title="ELSS Lock-in FAQ",
        text="\n\n".join(paragraphs),
    )
    chunks = chunk_document(doc)
    assert len(chunks) >= 1
    assert all(c.section_title == "general" for c in chunks)
    assert all(c.content.startswith("[Scheme: ELSS Lock-in FAQ | Source: AMFI | Topic: general]") for c in chunks)
    # Windows should stay roughly within the fallback budget.
    assert all(c.token_count <= 400 for c in chunks)


def test_fallback_keeps_markdown_table_rows_together() -> None:
    table = "\n".join(
        [
            "| Name | Value |",
            "|---|---|",
            "| Lock-in | 3 years |",
            "| Type | ELSS |",
        ]
    )
    prose = "ELSS funds have a statutory lock-in period under SEBI regulations."
    doc = _scheme_doc(
        source_id="amfi-elss",
        scheme_id=None,
        authority=SourceAuthority.AMFI,
        doc_type=DocType.FAQ,
        topics=["elss_lockin"],
        url="https://www.amfiindia.com/investor-corner/elss",
        title="ELSS",
        text=f"{prose}\n\n{table}\n\n{prose}",
    )
    chunks = chunk_document(doc)
    joined = "\n".join(c.content for c in chunks)
    assert "| Name | Value |" in joined
    assert "| Lock-in | 3 years |" in joined


@pytest.mark.skipif(not PROCESSED_DIR.is_dir(), reason="processed corpus not present")
@pytest.mark.parametrize("source_id", SCHEME_SOURCE_IDS)
def test_real_processed_scheme_pages(source_id: str) -> None:
    store = ProcessedStore(processed_dir=PROCESSED_DIR)
    chunks = chunk_source(source_id, store=store)
    topics = {c.section_title for c in chunks}

    assert {"expense_ratio", "exit_load", "min_sip", "riskometer", "benchmark"} <= topics
    joined = "\n".join(c.content for c in chunks)
    assert "Expense ratio" in joined
    assert "Exit load" in joined
    assert "Fund benchmark" in joined or "benchmark" in joined.lower()

    # Holdings / returns / peers must stay out of the index.
    assert "Over the past" not in joined
    assert "to compare" not in joined
    assert "| Sector | Instruments | Assets |" not in joined

    for chunk in chunks:
        assert "| Source: REFERENCE | Topic:" in chunk.content
        assert chunk.source_url is not None
        assert chunk.fetched_at == "2026-12-27"
        assert chunk.scheme_id is not None


@pytest.mark.skipif(not PROCESSED_DIR.is_dir(), reason="processed corpus not present")
def test_real_silver_vs_equity_exit_load() -> None:
    store = ProcessedStore(processed_dir=PROCESSED_DIR)
    silver = chunk_source("groww-hdfc-silver-etf-fof", store=store)
    mid = chunk_source("groww-hdfc-mid-cap", store=store)

    silver_exit = next(c.content for c in silver if c.section_title == "exit_load")
    mid_exit = next(c.content for c in mid if c.section_title == "exit_load")

    assert "15 days" in silver_exit
    assert "1 year" in mid_exit
    assert "15 days" not in mid_exit
