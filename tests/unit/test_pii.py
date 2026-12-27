"""Unit tests for deterministic PII detection (Phase 2).

Synthetic identifiers only. Assertions check categories and ensure matched
values never appear in return payloads or captured logs (PII-13).
"""

from __future__ import annotations

import logging

import pytest

from src.guardrails.pii import PIICategory, detect, has_pii, normalize_for_pii

# Synthetic fixtures — not real assigned identifiers.
_SYN_PAN = "ABCDE1234F"
_SYN_PAN_SPACED = "ABCDE 1234 F"
_SYN_PAN_LOWER = "abcde1234f"
_SYN_AADHAAR = "234567890121"
_SYN_AADHAAR_SPACED = "2345 6789 0121"
_SYN_AADHAAR_HYPHEN = "2345-6789-0121"
_SYN_PHONE = "9876543210"
_SYN_PHONE_PLUS = "+919876543210"
_SYN_PHONE_SPACED = "+91 98765 43210"
_SYN_PHONE_ZERO = "09876543210"
_SYN_EMAIL = "name+tag@example.co.in"
_SYN_OTP = "482913"
_SYN_FOLIO = "12345678/90"
_SYN_ACCOUNT = "123456789012"

_ALL_SYNTHETIC = [
    _SYN_PAN,
    _SYN_PAN_SPACED,
    _SYN_PAN_LOWER,
    _SYN_AADHAAR,
    _SYN_AADHAAR_SPACED,
    _SYN_AADHAAR_HYPHEN,
    _SYN_PHONE,
    _SYN_PHONE_PLUS,
    _SYN_PHONE_SPACED,
    _SYN_PHONE_ZERO,
    _SYN_EMAIL,
    _SYN_OTP,
    _SYN_FOLIO,
    _SYN_ACCOUNT,
]


def _assert_no_pii_leak(payload: object, caplog: pytest.LogCaptureFixture) -> None:
    blob = f"{payload!r}\n{caplog.text}"
    for value in _ALL_SYNTHETIC:
        assert value not in blob
        # Also reject lowercase forms of alphanumeric identifiers.
        if any(ch.isdigit() for ch in value):
            assert value.lower() not in blob.lower()


@pytest.mark.parametrize(
    ("text", "category"),
    [
        (f"My PAN is {_SYN_PAN}", PIICategory.PAN),
        (f"pan {_SYN_PAN_SPACED} please", PIICategory.PAN),
        (f"PAN: {_SYN_PAN_LOWER}", PIICategory.PAN),
        (f"Aadhaar {_SYN_AADHAAR}", PIICategory.AADHAAR),
        (f"uid {_SYN_AADHAAR_SPACED}", PIICategory.AADHAAR),
        (f"Aadhaar {_SYN_AADHAAR_HYPHEN}", PIICategory.AADHAAR),
        (f"Call me on {_SYN_PHONE_PLUS}", PIICategory.PHONE),
        (f"Phone {_SYN_PHONE_SPACED}", PIICategory.PHONE),
        (f"Mobile {_SYN_PHONE_ZERO}", PIICategory.PHONE),
        (f"Reach me at {_SYN_EMAIL}", PIICategory.EMAIL),
        (f"My OTP is {_SYN_OTP}", PIICategory.OTP),
        (f"{_SYN_OTP} is my OTP", PIICategory.OTP),
        (f"verification code {_SYN_OTP}", PIICategory.OTP),
        (f"Folio {_SYN_FOLIO}, what is the exit load?", PIICategory.ACCOUNT),
        (f"My account number is {_SYN_ACCOUNT}", PIICategory.ACCOUNT),
        (f"IFSC linked a/c {_SYN_ACCOUNT}", PIICategory.ACCOUNT),
    ],
)
def test_detects_all_pii_categories(
    text: str,
    category: PIICategory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    matches = detect(text)
    assert has_pii(text) is True
    assert any(m.category == category for m in matches)
    # Structured matches must not carry the sensitive value.
    for match in matches:
        assert not hasattr(match, "value") or getattr(match, "value", None) is None
        assert category.value not in text or match.category in PIICategory
    _assert_no_pii_leak(matches, caplog)


def test_aadhaar_shaped_blocked_even_without_valid_checksum(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # DES-02: mistyped / invalid checksum Aadhaar-shaped numbers still block.
    mistyped = "2345 6789 0122"
    caplog.set_level(logging.INFO)
    matches = detect(f"Aadhaar {mistyped}")
    assert any(m.category == PIICategory.AADHAAR for m in matches)
    assert mistyped not in caplog.text
    assert mistyped not in repr(matches)


def test_unicode_normalization_before_detection() -> None:
    # Full-width digits + zero-width space (INP-09).
    pan_fullwidth = "ＡＢＣＤＥ１２３４Ｆ"
    text = f"PAN {pan_fullwidth[:5]}\u200b{pan_fullwidth[5:]}"
    normalized = normalize_for_pii(text)
    assert "\u200b" not in normalized
    assert has_pii(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "SIP of Rs. 5000 for 3 years",
        "What is the NIFTY 500 benchmark?",
        "Do I need a PAN to invest?",
        "How do I get my account statement?",
        "Expense ratio for FY 2025-26",
        "Minimum SIP of 1,00,000 is high?",
        "What is an OTP used for in KYC?",
        "Tell me about folio statements in general",
    ],
)
def test_benign_queries_not_flagged(text: str) -> None:
    assert detect(text) == []
    assert has_pii(text) is False


def test_pii_with_advisory_still_detected() -> None:
    # Precedence is enforced by the synthesizer; detector must still flag PII.
    text = f"Should I invest? My PAN is {_SYN_PAN}"
    assert any(m.category == PIICategory.PAN for m in detect(text))
