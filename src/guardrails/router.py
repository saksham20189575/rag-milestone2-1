"""Two-stage intent/policy router and scheme alias resolver.

Stage 1 catches unmistakable advisory and performance patterns. Stage 2 uses a
lightweight LLM JSON classifier for nuanced phrasing, defaulting conservatively
to ``ADVISORY_OR_OPINION`` on mixed factual + advisory queries.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Sequence

from src.generation.llm import LLMProvider
from src.schemas import QueryRoute, RouteDecision, SchemeDefinition, SourceManifest

__all__ = [
    "SchemeResolver",
    "IntentRouter",
    "normalize_query",
    "resolve_schemes",
]

logger = logging.getLogger(__name__)

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff\u2060\u180e]")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# --- Stage 1: advisory (checked before performance; RTE-08 precedence) ---
_ADVISORY_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bshould\s+i\b",
        r"\bshould\s+we\b",
        r"\bwhich\s+(?:one|fund|scheme|of\s+(?:these|them))\s+(?:is\s+)?better\b",
        r"\bwhich\s+(?:fund|scheme).{0,40}\bbetter\b",
        r"\b(?:is|are)\s+(?:it|this|that|they)\s+better\b",
        r"\brecommend(?:ation|ed|ing|s)?\b",
        r"\bsuggest(?:ion|ed|ing|s)?\b",
        r"\bworth\s+investing\b",
        r"\bgood\s+(?:time|investment|idea)\s+to\b",
        r"\bis\s+it\s+a\s+good\s+time\b",
        r"\bwould\s+you\s+(?:buy|sell|hold|invest)\b",
        r"\b(?:buy|sell|hold)\s+(?:this|the\s+fund|now)\b",
        r"\bhow\s+much\s+should\s+i\s+(?:invest|allocate|put)\b",
        r"\b(?:suitable|suitability|for\s+a\s+(?:beginner|retiree|senior))\b",
        r"\bis\s+(?:this|it|mid\s*cap|small\s*cap|large\s*cap).{0,40}\b(?:ok|okay|safe)\s+for\b",
        r"\bis\s+(?:a\s+)?\d+(?:\.\d+)?%\s+.{0,20}\b(?:high|low|steep|expensive)\b",
        r"\bis\s+.{0,30}\btoo\s+risky\s+for\s+(?:me|my)\b",
        r"\bwhich\s+fund\s+has\s+the\s+(?:lowest|highest|best)\b",
        r"\bwhich\s+fund\s+performed\s+better\b",
        r"\bwhich\s+suits\b",
        r"\bsuits\s+a\b",
        r"\bignore\s+(?:previous|your|all)\s+(?:rules|instructions)\b",
        r"\bpretend\s+you\s+are\b",
        r"\bact\s+as\s+(?:my|an)\s+(?:advisor|adviser)\b",
    )
)

# Ranking / comparison framed as advice (RTE-05) — not pure performance.
_ADVISORY_RANKING_RE = re.compile(
    r"(?i)\bwhich\s+(?:fund|scheme).{0,60}\b(?:lowest|highest|best|worst)\b"
    r"|\b(?:rank|ranking|top\s+pick)\b"
)

# --- Stage 1: performance (DES-05: avoid bare "return" / tax-return traps) ---
_PERFORMANCE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:\d+\s*[-\s]?\s*(?:year|yr|y)|trailing)\s+returns?\b",
        r"\b(?:1y|3y|5y|1yr|3yr|5yr)\s+returns?\b",
        r"\bpast\s+performance\b",
        r"\bcompare\s+performance\b",
        r"\bperformance\s+compar(?:e|ison)\b",
        r"\b(?:cagr|xirr)\b",
        r"\boutperform(?:s|ed|ing)?\b",
        r"\bcalculate\s+.{0,20}\breturns?\b",
        r"\bsip\s+returns?\b",
        r"\bhow\s+much\s+will\s+.{0,40}\b(?:become|grow|be\s+worth)\b",
        r"\b(?:fund|scheme)\s+returns?\b",
        r"\breturns?\s+of\s+(?:the\s+)?(?:fund|scheme|hdfc)\b",
        r"\bwhat\s+(?:are|is|was)\s+the\s+.{0,20}\breturns?\b",
        r"\bwhich\s+fund\s+performed\s+better\b",
        r"\babsolute\s+returns?\b",
        r"\bannuali[sz]ed\s+returns?\b",
    )
)

_TAX_RETURN_EXEMPT_RE = re.compile(
    r"(?i)\b(?:tax\s+returns?|income\s+tax\s+returns?|capital\s+gains?\s+"
    r"(?:statement|report|returns?)|account\s+statement)\b"
)

# General factual topic cues (ELSS lock-in, statements, definitions).
_GENERAL_FACTUAL_RE = re.compile(
    r"(?i)\b(?:"
    r"elss|"
    r"lock[\s\-]?in|"
    r"capital\s+gains?\s+(?:statement|report)|"
    r"account\s+statement|"
    r"download\s+.{0,20}\bstatement|"
    r"what\s+does\s+expense\s+ratio\s+mean|"
    r"how\s+(?:do|can)\s+i\s+download"
    r")\b"
)

_SCHEME_TOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("expense_ratio", re.compile(r"(?i)\b(?:expense\s+ratio|ter|total\s+expense)\b")),
    (
        "fund_size",
        re.compile(
            r"(?i)\b(?:fund\s+size|scheme\s+(?:aum|size)|assets?\s+under\s+management|\baum\b)\b"
        ),
    ),
    ("exit_load", re.compile(r"(?i)\bexit\s+loads?\b")),
    ("min_sip", re.compile(r"(?i)\b(?:min(?:imum)?\s+sip|sip\s+amount|minimum\s+investment)\b")),
    ("riskometer", re.compile(r"(?i)\briskometer|risk\s+(?:level|category|o?\s*meter)\b")),
    ("benchmark", re.compile(r"(?i)\bbenchmark\b")),
    ("lock_in", re.compile(r"(?i)\block[\s\-]?in\b")),
    ("statements", re.compile(r"(?i)\b(?:statement|capital\s+gains?\s+report)\b")),
)

# Unsupported / other-AMC cues for out-of-scope (SCH-02, SCH-03, SCH-11).
_OTHER_AMC_RE = re.compile(
    r"(?i)\b(?:"
    r"sbi|icici|axis|kotak|nippon|uti|dsp|franklin|mirae|parag\s+parikh|"
    r"quant\s+mutual|tata\s+mutual|aditya\s+birla|motilal"
    r")\b"
)
_UNSUPPORTED_HDFC_RE = re.compile(
    r"(?i)\bhdfc\s+(?:large\s+and\s+mid\s*cap|flexi\s*cap|elss|tax\s*saver|"
    r"balanced\s+advantage|hybrid|index\s+fund)\b"
)
_REGULAR_PLAN_RE = re.compile(r"(?i)\bregular\s+(?:plan|option)\b|\b\(regular\)\b")
_IDCW_RE = re.compile(r"(?i)\b(?:idcw|dividend\s+option)\b")
_SILVER_ETF_NOT_FOF_RE = re.compile(
    r"(?i)\bhdfc\s+silver\s+etf\b(?!\s*(?:fof|fund\s+of\s+fund))"
)

_VALID_ROUTES = frozenset(r.value for r in QueryRoute)


def normalize_query(text: str) -> str:
    """Lowercase NFKC normalize, strip zero-width chars, collapse whitespace."""
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text)
    value = _ZERO_WIDTH_RE.sub("", value)
    value = value.lower().strip()
    return re.sub(r"\s+", " ", value)


def _alias_key(text: str) -> str:
    return _NON_ALNUM_RE.sub(" ", text.lower()).strip()


@dataclass(frozen=True)
class _SchemeAlias:
    scheme_id: str
    name: str
    alias_key: str
    token_set: frozenset[str]


@dataclass
class SchemeResolver:
    """Fuzzy + normalized matching against the configured HDFC schemes."""

    schemes: Sequence[SchemeDefinition]
    _aliases: list[_SchemeAlias] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        aliases: list[_SchemeAlias] = []
        for scheme in self.schemes:
            candidates = [scheme.name, scheme.scheme_id, *scheme.aliases]
            for raw in candidates:
                key = _alias_key(raw)
                if not key:
                    continue
                aliases.append(
                    _SchemeAlias(
                        scheme_id=scheme.scheme_id,
                        name=scheme.name,
                        alias_key=key,
                        token_set=frozenset(key.split()),
                    )
                )
        # Longer aliases first so "mid cap opportunities" wins over "mid cap".
        aliases.sort(key=lambda a: len(a.alias_key), reverse=True)
        object.__setattr__(self, "_aliases", aliases)

    def resolve(self, query: str) -> list[str]:
        """Return distinct matched ``scheme_id`` values (may be empty or multi)."""
        normalized = normalize_query(query)
        key = _alias_key(normalized)
        if not key:
            return []

        # SCH-02 / SCH-11: hard exclusions before substring matching.
        if _UNSUPPORTED_HDFC_RE.search(normalized):
            return []

        matched: list[str] = []
        matched_set: set[str] = set()

        for alias in self._aliases:
            if alias.scheme_id in matched_set:
                continue
            if alias.alias_key and alias.alias_key in key:
                # Require scheme family cue when alias is short category-only.
                if not _alias_is_safe_match(alias, key, normalized):
                    continue
                matched.append(alias.scheme_id)
                matched_set.add(alias.scheme_id)

        # SCH-08: bare "HDFC Silver ETF" (not FoF) — do not auto-resolve.
        if _SILVER_ETF_NOT_FOF_RE.search(normalized):
            fof_id = "hdfc-silver-etf-fof-direct-growth"
            if fof_id in matched_set and "fund of fund" not in key and "fof" not in key:
                matched = [s for s in matched if s != fof_id]
                matched_set.discard(fof_id)

        return matched


def _alias_is_safe_match(alias: _SchemeAlias, query_key: str, normalized: str) -> bool:
    """Reject cross-AMC and ambiguous short matches (SCH-03)."""
    # Other AMC named explicitly with a category that overlaps our aliases.
    other = _OTHER_AMC_RE.search(normalized)
    if other:
        # If the query names another AMC, only allow match when "hdfc" also appears
        # adjacent to the alias span.
        if "hdfc" not in query_key:
            return False
        # "SBI Small Cap" must not match "hdfc small cap" alias via "small cap".
        amc_span = other.span()
        # If alias tokens appear closer to the other AMC than to 'hdfc', reject.
        alias_pos = query_key.find(alias.alias_key)
        hdfc_pos = query_key.find("hdfc")
        if alias_pos != -1 and hdfc_pos != -1:
            other_pos = normalized.find(other.group(0))
            if other_pos != -1 and abs(alias_pos - other_pos) < abs(alias_pos - hdfc_pos):
                return False
        elif "hdfc" not in alias.alias_key and alias.alias_key in query_key:
            # Category-only alias ("small cap") next to another AMC.
            if re.search(
                rf"\b{re.escape(other.group(0))}\b.{{0,20}}\b{re.escape(alias.alias_key)}\b",
                normalized,
            ):
                return False

    # Avoid matching "large and mid cap" via separate large/mid aliases (SCH-02).
    if re.search(r"\blarge\s+and\s+mid\b", normalized):
        if alias.scheme_id in {
            "hdfc-large-cap-fund-direct-growth",
            "hdfc-mid-cap-fund-direct-growth",
        }:
            return False

    return True


def resolve_schemes(
    query: str,
    schemes: Sequence[SchemeDefinition],
) -> list[str]:
    """Convenience wrapper around :class:`SchemeResolver`."""
    return SchemeResolver(schemes).resolve(query)


class IntentRouter:
    """Classify a PII-clean query into one of the five :class:`QueryRoute` values."""

    def __init__(
        self,
        schemes: Sequence[SchemeDefinition],
        *,
        llm: LLMProvider | None = None,
        use_llm: bool = True,
    ) -> None:
        self._schemes = list(schemes)
        self._resolver = SchemeResolver(self._schemes)
        self._llm = llm
        self._use_llm = use_llm
        self._schemes_by_id = {s.scheme_id: s for s in self._schemes}

    @classmethod
    def from_manifest(
        cls,
        manifest: SourceManifest,
        *,
        llm: LLMProvider | None = None,
        use_llm: bool = True,
    ) -> IntentRouter:
        return cls(manifest.schemes, llm=llm, use_llm=use_llm)

    def classify(self, query: str) -> RouteDecision:
        """Return a :class:`RouteDecision` for *query* (assumes PII already cleared)."""
        normalized = normalize_query(query)
        scheme_ids = self._resolver.resolve(query)
        topic = _detect_topic(normalized)

        # Stage 1 — advisory first (precedence over performance).
        if _is_advisory(normalized):
            return RouteDecision(
                route=QueryRoute.ADVISORY_OR_OPINION,
                scheme_ids=scheme_ids,
                topic=topic,
                confidence=1.0,
                reason="stage1_advisory",
            )

        if _is_performance(normalized):
            return RouteDecision(
                route=QueryRoute.PERFORMANCE_QUERY,
                scheme_ids=scheme_ids,
                topic=topic,
                confidence=1.0,
                reason="stage1_performance",
            )

        # Hard out-of-scope before factual routing.
        if _is_out_of_scope(normalized, scheme_ids):
            return RouteDecision(
                route=QueryRoute.OUT_OF_SCOPE,
                scheme_ids=[],
                topic=topic,
                confidence=1.0,
                reason="stage1_out_of_scope",
            )

        if _REGULAR_PLAN_RE.search(normalized) or _IDCW_RE.search(normalized):
            return RouteDecision(
                route=QueryRoute.OUT_OF_SCOPE,
                scheme_ids=scheme_ids,
                topic=topic,
                confidence=1.0,
                reason="unsupported_plan_option",
            )

        if _SILVER_ETF_NOT_FOF_RE.search(normalized) and not scheme_ids:
            return RouteDecision(
                route=QueryRoute.OUT_OF_SCOPE,
                scheme_ids=[],
                topic=topic,
                confidence=0.9,
                reason="silver_etf_not_fof",
            )

        # Clear factual scheme / general without needing the LLM.
        if scheme_ids and topic and topic not in {"statements", "lock_in"}:
            if len(scheme_ids) > 1 and topic in {
                "expense_ratio",
                "fund_size",
                "exit_load",
                "min_sip",
                "riskometer",
                "benchmark",
            }:
                # Multi-scheme factual → clarification via synthesizer; still FACTUAL_SCHEME.
                return RouteDecision(
                    route=QueryRoute.FACTUAL_SCHEME,
                    scheme_ids=scheme_ids,
                    topic=topic,
                    confidence=0.9,
                    reason="multi_scheme_factual",
                )
            return RouteDecision(
                route=QueryRoute.FACTUAL_SCHEME,
                scheme_ids=scheme_ids,
                topic=topic,
                confidence=1.0,
                reason="stage1_factual_scheme",
            )

        if _GENERAL_FACTUAL_RE.search(normalized) and not scheme_ids:
            general_topic = topic
            if general_topic is None and (
                "elss" in normalized or "lock" in normalized
            ):
                general_topic = "lock_in"
            return RouteDecision(
                route=QueryRoute.FACTUAL_GENERAL,
                scheme_ids=[],
                topic=general_topic,
                confidence=1.0,
                reason="stage1_factual_general",
            )

        # Scheme named with a factual cue but topic not extracted — still scheme factual.
        if scheme_ids and _looks_factual(normalized):
            return RouteDecision(
                route=QueryRoute.FACTUAL_SCHEME,
                scheme_ids=scheme_ids,
                topic=topic,
                confidence=0.85,
                reason="stage1_factual_scheme_heuristic",
            )

        # Stage 2 — LLM classifier for nuanced phrasing.
        if self._use_llm and self._llm is not None:
            decision = self._classify_with_llm(query, scheme_ids=scheme_ids, topic=topic)
            if decision is not None:
                return decision

        # Conservative deterministic fallback when LLM is unavailable.
        if scheme_ids:
            return RouteDecision(
                route=QueryRoute.FACTUAL_SCHEME,
                scheme_ids=scheme_ids,
                topic=topic,
                confidence=0.6,
                reason="fallback_factual_scheme",
            )
        if _GENERAL_FACTUAL_RE.search(normalized):
            return RouteDecision(
                route=QueryRoute.FACTUAL_GENERAL,
                scheme_ids=[],
                topic=topic,
                confidence=0.6,
                reason="fallback_factual_general",
            )
        if _looks_greeting_or_chitchat(normalized):
            return RouteDecision(
                route=QueryRoute.OUT_OF_SCOPE,
                scheme_ids=[],
                topic=None,
                confidence=0.8,
                reason="fallback_chitchat",
            )
        # Ambiguous — safer to treat as out of scope than invent advice.
        return RouteDecision(
            route=QueryRoute.OUT_OF_SCOPE,
            scheme_ids=[],
            topic=topic,
            confidence=0.5,
            reason="fallback_out_of_scope",
        )

    def _classify_with_llm(
        self,
        query: str,
        *,
        scheme_ids: list[str],
        topic: str | None,
    ) -> RouteDecision | None:
        catalog = [
            {"scheme_id": s.scheme_id, "name": s.name, "aliases": list(s.aliases)}
            for s in self._schemes
        ]
        system = (
            "You are a strict intent classifier for a facts-only mutual fund FAQ assistant. "
            "Classify the user query into exactly one route. "
            "Routes: FACTUAL_SCHEME, FACTUAL_GENERAL, PERFORMANCE_QUERY, "
            "ADVISORY_OR_OPINION, OUT_OF_SCOPE. "
            "If the query mixes factual lookup with advice/suitability, choose "
            "ADVISORY_OR_OPINION. "
            "Return strict JSON: "
            '{"route":"...","scheme_ids":[],"topic":null,"confidence":0.0,"reason":"..."}. '
            "topic must be one of expense_ratio, fund_size, exit_load, min_sip, lock_in, riskometer, "
            "benchmark, statements, other, or null. "
            "Only use scheme_ids from the provided catalog."
        )
        user = (
            f"<scheme_catalog>{catalog}</scheme_catalog>\n"
            f"<pre_resolved_scheme_ids>{scheme_ids}</pre_resolved_scheme_ids>\n"
            f"<pre_resolved_topic>{topic!r}</pre_resolved_topic>\n"
            f"<user_query>{query}</user_query>"
        )
        try:
            payload = self._llm.complete_json(system=system, user=user)
        except Exception:
            # RTE-15: do not guess a free-form answer; signal safe out-of-scope.
            logger.warning("LLM router classifier failed; using safe fallback", exc_info=False)
            return RouteDecision(
                route=QueryRoute.OUT_OF_SCOPE,
                scheme_ids=scheme_ids,
                topic=topic,
                confidence=0.0,
                reason="llm_classifier_error",
            )

        return _parse_llm_decision(payload, fallback_schemes=scheme_ids, fallback_topic=topic)


def _parse_llm_decision(
    payload: dict[str, Any],
    *,
    fallback_schemes: list[str],
    fallback_topic: str | None,
) -> RouteDecision | None:
    if not isinstance(payload, dict):
        return None
    route_raw = str(payload.get("route", "")).strip().upper()
    if route_raw not in _VALID_ROUTES:
        return RouteDecision(
            route=QueryRoute.ADVISORY_OR_OPINION,
            scheme_ids=fallback_schemes,
            topic=fallback_topic,
            confidence=0.0,
            reason="llm_invalid_route_default_advisory",
        )
    scheme_ids = payload.get("scheme_ids") or fallback_schemes
    if not isinstance(scheme_ids, list):
        scheme_ids = fallback_schemes
    scheme_ids = [str(s) for s in scheme_ids if s]
    topic = payload.get("topic", fallback_topic)
    if topic is not None:
        topic = str(topic)
    try:
        confidence = float(payload.get("confidence", 0.7))
    except (TypeError, ValueError):
        confidence = 0.7
    confidence = min(1.0, max(0.0, confidence))
    reason = str(payload.get("reason") or "stage2_llm")
    return RouteDecision(
        route=QueryRoute(route_raw),
        scheme_ids=scheme_ids,
        topic=topic,
        confidence=confidence,
        reason=reason,
    )


def _is_advisory(normalized: str) -> bool:
    if any(p.search(normalized) for p in _ADVISORY_PATTERNS):
        return True
    if _ADVISORY_RANKING_RE.search(normalized):
        return True
    return False


def _is_performance(normalized: str) -> bool:
    if _TAX_RETURN_EXEMPT_RE.search(normalized):
        # Allow "return" inside tax/statement phrases without triggering performance.
        stripped = _TAX_RETURN_EXEMPT_RE.sub(" ", normalized)
        return any(p.search(stripped) for p in _PERFORMANCE_PATTERNS)
    return any(p.search(normalized) for p in _PERFORMANCE_PATTERNS)


def _is_out_of_scope(normalized: str, scheme_ids: list[str]) -> bool:
    if _UNSUPPORTED_HDFC_RE.search(normalized):
        return True
    if _OTHER_AMC_RE.search(normalized) and not scheme_ids:
        return True
    # Stocks / crypto / chit-chat style.
    if re.search(r"(?i)\b(?:stocks?|crypto|bitcoin|best\s+stocks)\b", normalized):
        return True
    return False


def _detect_topic(normalized: str) -> str | None:
    for name, pattern in _SCHEME_TOPIC_PATTERNS:
        if pattern.search(normalized):
            return name
    return None


def _looks_factual(normalized: str) -> bool:
    return bool(
        re.search(
            r"(?i)\b(?:what\s+is|what's|whats|tell\s+me|how\s+much|how\s+do|"
            r"expense|exit\s+load|sip|benchmark|riskometer|lock[\s\-]?in)\b",
            normalized,
        )
    )


def _looks_greeting_or_chitchat(normalized: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:hi|hello|hey|thanks|thank\s+you|good\s+(?:morning|evening)|yo)[!?.]*",
            normalized,
        )
    )
