"""Unit tests for Pydantic v2 data contracts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.config import DISCLAIMER
from src.schemas import (
    ChatRequest,
    ChatResponse,
    ChunkRecord,
    ConfigResponse,
    DocType,
    DocumentRecord,
    GeneratedAnswer,
    HealthResponse,
    HealthStatus,
    ParserType,
    QueryRoute,
    ResponseType,
    RouteDecision,
    SchemeDefinition,
    SourceAuthority,
    SourceEntry,
    SourceManifest,
)


def test_chat_request_validates_empty_and_length_bounds() -> None:
    # Valid boundaries including exact 500 chars (INP-03)
    assert ChatRequest(query="What is the exit load?").query == "What is the exit load?"
    exact_500 = "a" * 500
    assert ChatRequest(query=exact_500).query == exact_500

    # Empty / whitespace-only rejected (INP-01)
    for bad in ("", "   ", "\t\n"):
        with pytest.raises(ValidationError):
            ChatRequest(query=bad)

    # > 500 chars rejected without silent truncation (INP-02)
    with pytest.raises(ValidationError):
        ChatRequest(query="a" * 501)

    # Unexpected extra fields rejected (INP-05)
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({"query": "Exit load?", "extra_field": 123})


def test_chat_response_enforces_https_footer_disclaimer_and_enum() -> None:
    valid = ChatResponse(
        answer="The exit load is 1% if redeemed within 1 year.",
        source_url="https://www.hdfcfund.com/schemes/mid-cap",
        source_label="HDFC Mutual Fund — Scheme Document",
        footer="Last updated from sources: 2026-12-27",
        response_type=ResponseType.FACTUAL,
    )
    assert valid.disclaimer == DISCLAIMER

    # CLARIFICATION enum exists (DES-10)
    clarification = ChatResponse(
        answer="Please specify which HDFC Mutual Fund scheme you are asking about.",
        source_url="https://www.hdfcfund.com/schemes",
        source_label="HDFC Mutual Fund",
        footer="Last updated from sources: 2026-12-27",
        response_type=ResponseType.CLARIFICATION,
    )
    assert clarification.response_type == ResponseType.CLARIFICATION

    # Non-https URL rejected
    for bad_url in (
        "http://www.hdfcfund.com/schemes",
        "javascript:alert(1)",
        "www.hdfcfund.com/schemes",
        "https://hdfcfund.com/has space",
        "https://localhost/test",
    ):
        with pytest.raises(ValidationError):
            ChatResponse(
                answer="Factual answer.",
                source_url=bad_url,
                source_label="HDFC Mutual Fund",
                footer="Last updated from sources: 2026-12-27",
                response_type=ResponseType.FACTUAL,
            )

    # Invalid footer format or impossible calendar date rejected
    for bad_footer in (
        "Updated: 2026-12-27",
        "Last updated from sources: 27-12-2026",
        "Last updated from sources: 2026-02-30",
    ):
        with pytest.raises(ValidationError):
            ChatResponse(
                answer="Factual answer.",
                source_url="https://www.hdfcfund.com/schemes",
                source_label="HDFC Mutual Fund",
                footer=bad_footer,
                response_type=ResponseType.FACTUAL,
            )

    # Altered disclaimer rejected
    with pytest.raises(ValidationError):
        ChatResponse.model_validate(
            {
                "answer": "Factual answer.",
                "source_url": "https://www.hdfcfund.com/schemes",
                "source_label": "HDFC Mutual Fund",
                "footer": "Last updated from sources: 2026-12-27",
                "response_type": "FACTUAL",
                "disclaimer": "Not financial advice.",
            }
        )

    # Invalid response_type rejected
    with pytest.raises(ValidationError):
        ChatResponse.model_validate(
            {
                "answer": "Factual answer.",
                "source_url": "https://www.hdfcfund.com/schemes",
                "source_label": "HDFC Mutual Fund",
                "footer": "Last updated from sources: 2026-12-27",
                "response_type": "UNKNOWN_TYPE",
            }
        )


def test_source_manifest_supports_single_multi_and_general_sources() -> None:
    manifest = SourceManifest(
        allowlist_domains=["HDFCFUND.COM", "www.hdfcfund.com", "amfiindia.com"],
        schemes=[
            SchemeDefinition(
                scheme_id="hdfc-mid-cap-fund-direct-growth",
                name="HDFC Mid Cap Fund Direct Growth",
                amc="HDFC Mutual Fund",
                aliases=["hdfc mid cap"],
                factsheet_url="https://www.hdfcfund.com/factsheet.pdf",
            ),
            SchemeDefinition(
                scheme_id="hdfc-small-cap-fund-direct-growth",
                name="HDFC Small Cap Fund Direct Growth",
                amc="HDFC Mutual Fund",
                aliases=["hdfc small cap"],
                factsheet_url="https://www.hdfcfund.com/factsheet.pdf",
            ),
        ],
        sources=[
            SourceEntry(
                source_id="mid-cap-page",
                scheme_id="hdfc-mid-cap-fund-direct-growth",
                authority=SourceAuthority.AMC,
                doc_type=DocType.SCHEME_PAGE,
                topics=["expense_ratio"],
                url="https://www.hdfcfund.com/mid-cap",
                parser=ParserType.HTML,
            ),
            # Multi-scheme monthly factsheet PDF (DES-09)
            SourceEntry(
                source_id="hdfc-monthly-factsheet",
                scheme_ids=[
                    "hdfc-mid-cap-fund-direct-growth",
                    "hdfc-small-cap-fund-direct-growth",
                ],
                authority=SourceAuthority.AMC,
                doc_type=DocType.FACTSHEET,
                topics=["expense_ratio", "benchmark"],
                url="https://www.hdfcfund.com/factsheet.pdf",
                parser=ParserType.PDF,
            ),
            # General MF FAQ
            SourceEntry(
                source_id="amfi-elss-faq",
                authority=SourceAuthority.AMFI,
                doc_type=DocType.FAQ,
                topics=["elss_lockin"],
                url="https://www.amfiindia.com/investor-corner/elss",
                parser=ParserType.HTML,
            ),
        ],
    )

    assert manifest.allowlist_domains[0] == "hdfcfund.com"
    assert manifest.sources[0].scheme_ids == ["hdfc-mid-cap-fund-direct-growth"]
    assert manifest.sources[1].scheme_id is None
    assert len(manifest.sources[1].scheme_ids) == 2
    assert manifest.sources[2].scheme_ids == []


def test_source_manifest_rejects_unknown_scheme_reference() -> None:
    with pytest.raises(ValidationError):
        SourceManifest(
            allowlist_domains=["www.hdfcfund.com"],
            schemes=[
                SchemeDefinition(
                    scheme_id="hdfc-mid-cap-fund-direct-growth",
                    name="HDFC Mid Cap Fund Direct Growth",
                    amc="HDFC Mutual Fund",
                    factsheet_url="https://www.hdfcfund.com/factsheet.pdf",
                )
            ],
            sources=[
                SourceEntry(
                    source_id="bad-ref",
                    scheme_id="non-existent-scheme",
                    authority=SourceAuthority.AMC,
                    doc_type=DocType.SCHEME_PAGE,
                    url="https://www.hdfcfund.com/other",
                    parser=ParserType.HTML,
                )
            ],
        )


def test_generated_answer_requires_chunk_id_and_text_when_sufficient() -> None:
    ok = GeneratedAnswer(
        sufficient_evidence=True,
        answer="Minimum SIP is Rs. 100.",
        cited_chunk_id="src-1#chunk-01",
    )
    assert ok.cited_chunk_id == "src-1#chunk-01"

    abstain = GeneratedAnswer(sufficient_evidence=False)
    assert abstain.cited_chunk_id is None

    with pytest.raises(ValidationError):
        GeneratedAnswer(sufficient_evidence=True, answer="Minimum SIP is Rs. 100.")

    with pytest.raises(ValidationError):
        GeneratedAnswer(sufficient_evidence=True, answer="   ", cited_chunk_id="src-1#chunk-01")


def test_config_health_document_chunk_and_route_models() -> None:
    cfg = ConfigResponse(
        welcome_message="Ask factual questions about HDFC Mutual Fund schemes.",
        example_questions=[
            "What is the expense ratio of HDFC Mid Cap Fund Direct Growth?",
            "What is the exit load for HDFC Small Cap Fund Direct Growth?",
            "How do I download a mutual fund capital gains statement?",
        ],
        supported_schemes=["HDFC Mid Cap Fund Direct Growth"],
        corpus_last_updated="2026-12-27",
    )
    assert cfg.disclaimer == DISCLAIMER

    # Exactly 3 example questions required
    with pytest.raises(ValidationError):
        ConfigResponse(
            welcome_message="Welcome",
            example_questions=["Q1", "Q2"],
            supported_schemes=["HDFC Mid Cap Fund Direct Growth"],
        )

    health = HealthResponse(
        status=HealthStatus.OK,
        index_ready=True,
        document_count=5,
        chunk_count=42,
        corpus_last_updated="2026-12-27",
    )
    assert health.index_ready is True

    doc = DocumentRecord(
        source_id="mid-cap-page",
        scheme_id="hdfc-mid-cap-fund-direct-growth",
        authority=SourceAuthority.AMC,
        doc_type=DocType.SCHEME_PAGE,
        url="https://www.hdfcfund.com/mid-cap",
        content_hash="abc123",
        fetched_at="2026-12-27",
        last_checked_at="2026-12-27",
        document_date="2026-11-30",
    )
    assert doc.document_date == "2026-11-30"

    chunk = ChunkRecord(
        chunk_id="mid-cap-page#01",
        source_id="mid-cap-page",
        scheme_id="hdfc-mid-cap-fund-direct-growth",
        section_title="Exit Load",
        topics=["exit_load"],
        content="[Scheme: HDFC Mid Cap Fund | Source: AMC | Section: Exit Load]\n1% within 1 year.",
        token_count=20,
    )
    assert chunk.token_count == 20

    decision = RouteDecision(
        route=QueryRoute.FACTUAL_SCHEME,
        scheme_ids=["hdfc-mid-cap-fund-direct-growth"],
        topic="exit_load",
        confidence=0.95,
    )
    assert decision.route == QueryRoute.FACTUAL_SCHEME
