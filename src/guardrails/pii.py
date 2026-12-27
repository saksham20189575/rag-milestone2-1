"""Deterministic PII detection for pre-query privacy blocking.

Detects PAN, Aadhaar, Indian phone numbers, emails, OTP phrases, and
account/folio identifiers. Matched values are never returned or logged
(problemStatement §8.2, PII-13).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "PIICategory",
    "PIIMatch",
    "detect",
    "has_pii",
    "normalize_for_pii",
]

logger = logging.getLogger(__name__)

# Zero-width / format chars that can obfuscate identifiers (INP-09).
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff\u2060\u180e]")

# PAN: 5 letters + 4 digits + 1 letter (case-insensitive; optional spaces) — PII-01.
_PAN_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z]{5})\s*([0-9]{4})\s*([A-Za-z])(?![A-Za-z0-9])",
)

# Aadhaar-shaped: 12 digits, optional space/hyphen grouping (DES-02: shape only).
_AADHAAR_GROUPED_RE = re.compile(
    r"(?<!\d)([2-9]\d{3})[\s\-]?(\d{4})[\s\-]?(\d{4})(?!\d)",
)

# Email (incl. plus-tags and multi-part TLDs) — PII-04.
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])"
    r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
    r"(?![A-Za-z0-9._%+\-])",
)

# OTP keyword near 4–8 digits, either word order — PII-05.
_OTP_KEYWORD_RE = re.compile(
    r"\b(?:otp|one[\s\-]?time[\s\-]?pass(?:word|code)?|verification[\s\-]?code)\b",
    re.IGNORECASE,
)
_OTP_DIGITS_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")

# Account / folio / IFSC context keywords near digit runs — PII-06.
_ACCOUNT_KEYWORD_RE = re.compile(
    r"\b(?:account|a/?c|acct|folio|bank|ifsc|account\s*no\.?|a/c\s*no\.?)\b",
    re.IGNORECASE,
)
# Folio-style: digits with optional slash segment (e.g. 12345678/90).
_FOLIO_NEAR_RE = re.compile(
    r"(?<!\d)(\d{8,18}(?:/\d{1,4})?)(?!\d)",
)

# Bare account-length digit string with no keyword (PII-08): 9–18 digits.
_BARE_ACCOUNT_RE = re.compile(r"(?<!\d)(\d{9,18})(?!\d)")

# Phone after separator stripping (DES-01).
_PHONE_NORMALIZED_RE = re.compile(r"(?<!\d)(?:\+?91|0)?([6-9]\d{9})(?!\d)")

# Benign financial / index amounts that must not trigger account/phone rules.
_BENIGN_AMOUNT_CONTEXT_RE = re.compile(
    r"(?:"
    r"\b(?:rs\.?|inr|₹)\s*[\d,]+"
    r"|\bnifty\s*\d+"
    r"|\bsensex\s*\d+"
    r"|\bsip\b"
    r"|\d{4}\s*[-–]\s*\d{2,4}"  # FY ranges like 2025-26
    r"|\b\d{1,3}(?:,\d{2}){1,}(?!\d)"  # Indian grouping 1,00,000
    r")",
    re.IGNORECASE,
)

class PIICategory(StrEnum):
    PAN = "PAN"
    AADHAAR = "AADHAAR"
    PHONE = "PHONE"
    EMAIL = "EMAIL"
    OTP = "OTP"
    ACCOUNT = "ACCOUNT"


@dataclass(frozen=True, slots=True)
class PIIMatch:
    """A detected PII category — never carries the matched sensitive value."""

    category: PIICategory


def normalize_for_pii(text: str) -> str:
    """Unicode NFKC normalize and strip zero-width characters (INP-09)."""
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", text)
    return _ZERO_WIDTH_RE.sub("", normalized)


def detect(text: str) -> list[PIIMatch]:
    """Return structured PII categories found in *text* (no values echoed)."""
    if not text or not text.strip():
        return []

    normalized = normalize_for_pii(text)
    matches: list[PIIMatch] = []
    seen: set[PIICategory] = set()

    def _add(category: PIICategory) -> None:
        if category not in seen:
            seen.add(category)
            matches.append(PIIMatch(category=category))

    if _PAN_RE.search(normalized):
        _add(PIICategory.PAN)

    if _AADHAAR_GROUPED_RE.search(normalized):
        _add(PIICategory.AADHAAR)

    if _EMAIL_RE.search(normalized):
        _add(PIICategory.EMAIL)

    if _has_otp(normalized):
        _add(PIICategory.OTP)

    if _has_account_or_folio(normalized):
        _add(PIICategory.ACCOUNT)

    if _has_phone(normalized):
        _add(PIICategory.PHONE)

    if matches:
        # Log only categories — never the query or matched substrings (PII-13).
        logger.info(
            "PII detected: categories=%s",
            ",".join(sorted(m.category.value for m in matches)),
        )

    return matches


def has_pii(text: str) -> bool:
    """Return True if any prohibited identifier is present."""
    return bool(detect(text))


def _has_otp(text: str) -> bool:
    keywords = list(_OTP_KEYWORD_RE.finditer(text))
    if not keywords:
        return False
    digits = list(_OTP_DIGITS_RE.finditer(text))
    if not digits:
        return False
    for kw in keywords:
        for dig in digits:
            # Require proximity so "OTP" FAQ questions without codes pass (PII-10).
            gap = min(abs(kw.start() - dig.end()), abs(dig.start() - kw.end()))
            if gap <= 40:
                return True
    return False


def _has_account_or_folio(text: str) -> bool:
    keywords = list(_ACCOUNT_KEYWORD_RE.finditer(text))
    # "account statement" / "Do I need a PAN" style — keyword without digits nearby.
    if keywords:
        for kw in keywords:
            window_start = max(0, kw.start() - 8)
            window_end = min(len(text), kw.end() + 48)
            window = text[window_start:window_end]
            if _FOLIO_NEAR_RE.search(window):
                # Skip when the only digits are clearly amounts / FY labels nearby.
                if _is_benign_numeric_window(window):
                    continue
                return True

    # Bare long digit runs (PII-08), excluding benign financial contexts.
    for match in _BARE_ACCOUNT_RE.finditer(text):
        span_start = max(0, match.start() - 24)
        span_end = min(len(text), match.end() + 24)
        window = text[span_start:span_end]
        if _is_benign_numeric_window(window):
            continue
        # 12-digit Aadhaar-shaped already covered; still count as account if bare.
        digits = re.sub(r"\D", "", match.group(1))
        if 9 <= len(digits) <= 18:
            return True
    return False


def _has_phone(text: str) -> bool:
    # Work on a digit/plus copy so spaced phones still match (DES-01).
    compact = re.sub(r"[\s\-().]", "", text)
    for match in _PHONE_NORMALIZED_RE.finditer(compact):
        # Locate approximate original window for benign-context checks.
        # Use the 10-digit national number against the original text.
        national = match.group(1)
        if national in re.sub(r"\D", "", text) or national in compact:
            # Avoid flagging NIFTY / amount contexts that happen to contain 10 digits.
            if _looks_like_benign_ten_digits(text, national):
                continue
            return True
    # Also try original text with flexible separators.
    spaced = re.compile(
        r"(?<!\d)(?:\+?91[\s\-.]*)?(?:0[\s\-.]*)?([6-9](?:[\s\-.]*\d){9})(?!\d)"
    )
    for match in spaced.finditer(text):
        digits = re.sub(r"\D", "", match.group(1))
        if len(digits) == 10 and digits[0] in "6789":
            if _looks_like_benign_ten_digits(text, digits):
                continue
            return True
    return False


def _is_benign_numeric_window(window: str) -> bool:
    if _BENIGN_AMOUNT_CONTEXT_RE.search(window):
        return True
    # "account statement" without a number attached.
    if re.search(r"\baccount\s+statement\b", window, re.IGNORECASE) and not re.search(
        r"\d{8,}", window
    ):
        return True
    return False


def _looks_like_benign_ten_digits(text: str, national: str) -> bool:
    """True when a 10-digit sequence is part of a known non-phone pattern."""
    # Indian currency with commas can produce long digit runs after stripping.
    if re.search(r"(?:rs\.?|inr|₹)\s*[\d,]*" + re.escape(national[:4]), text, re.I):
        return True
    if re.search(r"\bnifty\s*" + re.escape(national[:3]), text, re.I):
        return True
    return False
