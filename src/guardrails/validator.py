"""Post-generation compliance validator.

Enforces sentence limits, single allowlisted citation, exact footer format,
and content-safety scans for advisory / return-calculation phrases
(architecture §3.6). Fixed policy templates can skip the content-safety scan
(DES-06).
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from src.ingestion.manifest import is_domain_allowed
from src.schemas import ChatResponse, ValidationResult

__all__ = [
    "FOOTER_RE",
    "count_sentences",
    "split_sentences",
    "validate",
    "validate_response",
]

FOOTER_RE = re.compile(r"^Last updated from sources: \d{4}-\d{2}-\d{2}$")

# Abbreviations / decimals that must not end a sentence (GEN-08).
_PROTECTED_ABBREVS = (
    "e.g.",
    "i.e.",
    "etc.",
    "vs.",
    "mr.",
    "mrs.",
    "ms.",
    "dr.",
    "no.",
    "rs.",
    "inr.",
)

_URL_IN_TEXT_RE = re.compile(
    r"(?i)\b(?:https?://|www\.)\S+|\[([^\]]+)\]\(\s*https?://[^)]+\)"
)

_BANNED_ADVISORY_RE = re.compile(
    r"(?i)\b(?:"
    r"you should|"
    r"you must|"
    r"i recommend|"
    r"we recommend|"
    r"recommend(?:ing|ed)?|"
    r"better option|"
    r"better choice|"
    r"good investment|"
    r"guaranteed|"
    r"outperforms|"
    r"outperformed|"
    r"worth investing|"
    r"buy this|"
    r"sell this|"
    r"hold this"
    r")\b"
)

# Computed / quoted return figures that must not appear in generated answers.
_RETURN_FIGURE_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:cagr|xirr|absolute return|annuali[sz]ed return)\b|"
    r"\b(?:returned|gained|grew)\s+\d+(?:\.\d+)?\s*%|"
    r"\b\d+(?:\.\d+)?\s*%\s*(?:cagr|xirr|return)"
    r")"
)

_MAX_ANSWER_CHARS = 800


def split_sentences(text: str) -> list[str]:
    """Split *text* into sentences without breaking on financial decimals."""
    if not text or not text.strip():
        return []

    # Bullet / numbered list items count as separate sentences (GEN-09).
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) > 1 and all(re.match(r"^(?:[-*]|\d+[.)])\s+\S", ln) for ln in lines):
        return [re.sub(r"^(?:[-*]|\d+[.)])\s+", "", ln).strip() for ln in lines]

    protected = text
    placeholders: dict[str, str] = {}

    def _protect(match: re.Match[str]) -> str:
        key = f"⟦P{len(placeholders)}⟧"
        placeholders[key] = match.group(0)
        return key

    # Protect Rs. / No. / e.g. style abbreviations.
    for abbr in _PROTECTED_ABBREVS:
        protected = re.sub(re.escape(abbr), _protect, protected, flags=re.IGNORECASE)

    # Protect decimal numbers: 0.76%, Rs amounts already partly handled.
    protected = re.sub(r"\d+\.\d+", _protect, protected)

    parts: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(protected):
        ch = protected[i]
        buf.append(ch)
        if ch in ".!?":
            nxt = protected[i + 1] if i + 1 < len(protected) else ""
            if nxt == "" or nxt.isspace() or nxt in "\"'”)":
                sentence = "".join(buf).strip()
                if sentence:
                    parts.append(sentence)
                buf = []
        i += 1
    trailing = "".join(buf).strip()
    if trailing:
        parts.append(trailing)

    restored: list[str] = []
    for part in parts:
        for key, value in placeholders.items():
            part = part.replace(key, value)
        restored.append(part.strip())
    return [p for p in restored if p]


def count_sentences(text: str) -> int:
    """Return the financial-aware sentence count for *text*."""
    return len(split_sentences(text))


def validate(
    answer: str,
    source_url: str,
    footer: str,
    *,
    allowlist_domains: frozenset[str] | set[str] | list[str],
    check_content_safety: bool = True,
    max_sentences: int = 3,
) -> ValidationResult:
    """Validate a assembled response body against compliance rules."""
    violations: list[str] = []
    allowlist = frozenset(d.strip().lower() for d in allowlist_domains if d and d.strip())

    sentences = count_sentences(answer)
    if sentences < 1:
        violations.append("answer must contain at least 1 sentence")
    elif sentences > max_sentences:
        violations.append(
            f"answer has {sentences} sentences; maximum allowed is {max_sentences}"
        )

    if len(answer) > _MAX_ANSWER_CHARS:
        violations.append(
            f"answer exceeds length cap of {_MAX_ANSWER_CHARS} characters (GEN-09)"
        )

    if not source_url or not source_url.strip():
        violations.append("source_url is missing")
    else:
        parsed = urlsplit(source_url)
        if parsed.scheme != "https":
            violations.append("source_url must use https://")
        hostname = parsed.hostname
        if not is_domain_allowed(hostname, allowlist):
            violations.append(
                f"source_url domain is not allowlisted: {hostname!r}"
            )

    if _URL_IN_TEXT_RE.search(answer or ""):
        violations.append("answer must not embed URLs; only source_url may hold a link")

    if not FOOTER_RE.match(footer or ""):
        violations.append(
            "footer must match 'Last updated from sources: YYYY-MM-DD'"
        )

    if check_content_safety:
        if _BANNED_ADVISORY_RE.search(answer or ""):
            violations.append("answer contains banned advisory phrasing")
        if _RETURN_FIGURE_RE.search(answer or ""):
            violations.append("answer contains prohibited return figures or calculations")

    return ValidationResult(passed=len(violations) == 0, violations=violations)


def validate_response(
    response: ChatResponse,
    *,
    allowlist_domains: frozenset[str] | set[str] | list[str],
    check_content_safety: bool | None = None,
    max_sentences: int = 3,
) -> ValidationResult:
    """Validate a :class:`ChatResponse`, skipping safety scan for fixed refusals."""
    if check_content_safety is None:
        # Fixed policy templates may contain words like "recommend" in refusal
        # text (DES-06); only scan free-form factual generations by default.
        from src.schemas import ResponseType

        check_content_safety = response.response_type == ResponseType.FACTUAL

    return validate(
        response.answer,
        response.source_url,
        response.footer,
        allowlist_domains=allowlist_domains,
        check_content_safety=check_content_safety,
        max_sentences=max_sentences,
    )
