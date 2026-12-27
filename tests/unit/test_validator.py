"""Unit tests for post-generation compliance validation (Phase 2)."""

from __future__ import annotations

from src.config import POLICY_CITATION_DOMAINS
from src.generation.prompts import (
    DEFAULT_AMFI_EDUCATION_URL,
    DEFAULT_SEBI_INVESTOR_URL,
    build_advisory_refusal,
    build_footer,
    build_out_of_scope_response,
    build_performance_redirect,
    build_pii_refusal,
    build_scheme_disambiguation,
)
from src.guardrails.validator import count_sentences, split_sentences, validate, validate_response
from src.schemas import ChatResponse, ResponseType, SchemeDefinition

_ALLOWLIST = frozenset(
    {
        "groww.in",
        "www.groww.in",
        *POLICY_CITATION_DOMAINS,
    }
)


def test_financial_aware_sentence_splitting() -> None:
    text = (
        "HDFC Mid Cap Fund Direct Growth has an expense ratio of 0.76%. "
        "The minimum SIP is Rs. 100. "
        "See also the riskometer classification, e.g. Very High risk."
    )
    sentences = split_sentences(text)
    assert len(sentences) == 3
    assert count_sentences(text) == 3
    # Decimals / abbreviations must not create extra splits (GEN-08).
    assert not any(s.strip() == "%" for s in sentences)


def test_sentence_count_bounds() -> None:
    ok = validate(
        answer="The exit load is 1% if redeemed within 1 year.",
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        footer=build_footer("2026-12-27"),
        allowlist_domains=_ALLOWLIST,
        check_content_safety=True,
    )
    assert ok.passed is True

    too_many = validate(
        answer=(
            "Sentence one. Sentence two. Sentence three. Sentence four."
        ),
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        footer=build_footer("2026-12-27"),
        allowlist_domains=_ALLOWLIST,
    )
    assert too_many.passed is False
    assert any("sentences" in v for v in too_many.violations)

    empty = validate(
        answer="   ",
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        footer=build_footer("2026-12-27"),
        allowlist_domains=_ALLOWLIST,
    )
    assert empty.passed is False


def test_disallowed_and_embedded_urls() -> None:
    result = validate(
        answer="The expense ratio is 0.73%.",
        source_url="https://evil.example/not-allowed",
        footer=build_footer("2026-12-27"),
        allowlist_domains=_ALLOWLIST,
    )
    assert result.passed is False
    assert any("allowlisted" in v for v in result.violations)

    embedded = validate(
        answer="See https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth for details.",
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        footer=build_footer("2026-12-27"),
        allowlist_domains=_ALLOWLIST,
    )
    assert embedded.passed is False
    assert any("embed" in v.lower() for v in embedded.violations)

    markdown = validate(
        answer="Read [here](https://www.amfiindia.com/foo).",
        source_url=DEFAULT_AMFI_EDUCATION_URL,
        footer=build_footer("2026-12-27"),
        allowlist_domains=_ALLOWLIST,
    )
    assert markdown.passed is False


def test_footer_format_enforced() -> None:
    result = validate(
        answer="The benchmark is NIFTY Midcap 150 Total Return Index.",
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        footer="Last updated: 2026-12-27",
        allowlist_domains=_ALLOWLIST,
    )
    assert result.passed is False
    assert any("footer" in v for v in result.violations)

    exact = validate(
        answer="The benchmark is NIFTY Midcap 150 Total Return Index.",
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        footer="Last updated from sources: 2026-12-27",
        allowlist_domains=_ALLOWLIST,
    )
    assert exact.passed is True


def test_banned_advisory_and_return_phrases() -> None:
    advisory = validate(
        answer="You should invest in this fund because it is a better option.",
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        footer=build_footer("2026-12-27"),
        allowlist_domains=_ALLOWLIST,
        check_content_safety=True,
    )
    assert advisory.passed is False
    assert any("advisory" in v for v in advisory.violations)

    returns = validate(
        answer="The fund returned 18.5% CAGR over three years.",
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        footer=build_footer("2026-12-27"),
        allowlist_domains=_ALLOWLIST,
        check_content_safety=True,
    )
    assert returns.passed is False
    assert any("return" in v.lower() for v in returns.violations)


def test_policy_templates_pass_validator_without_content_safety() -> None:
    """Fixed refusals may use words like 'advice'; content safety is skipped (DES-06)."""
    templates = [
        build_pii_refusal("2026-12-27", source_url=DEFAULT_SEBI_INVESTOR_URL),
        build_advisory_refusal(DEFAULT_AMFI_EDUCATION_URL, "2026-12-27"),
        build_out_of_scope_response("2026-12-27"),
        build_scheme_disambiguation("2026-12-27"),
        build_performance_redirect(
            SchemeDefinition(
                scheme_id="hdfc-mid-cap-fund-direct-growth",
                name="HDFC Mid Cap Fund Direct Growth",
                amc="HDFC Mutual Fund",
                factsheet_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
            ),
            "2026-12-27",
        ),
    ]
    for response in templates:
        assert count_sentences(response.answer) <= 3
        result = validate_response(response, allowlist_domains=_ALLOWLIST)
        assert result.passed is True, (response.response_type, result.violations)


def test_factual_response_helper() -> None:
    response = ChatResponse(
        answer="HDFC Mid Cap Fund Direct Growth has an expense ratio of 0.73%.",
        source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        source_label="Groww",
        footer=build_footer("2026-12-27"),
        response_type=ResponseType.FACTUAL,
    )
    assert validate_response(response, allowlist_domains=_ALLOWLIST).passed is True


def test_bullet_list_counts_as_multiple_sentences() -> None:
    text = "- Exit load is 1%.\n- Minimum SIP is Rs. 100.\n- Riskometer is Very High."
    assert count_sentences(text) == 3
