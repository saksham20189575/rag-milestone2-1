"""Pydantic v2 data contracts for ingestion, retrieval, guardrails, and REST APIs."""

from __future__ import annotations

import re
from datetime import date
from enum import StrEnum
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from src.config import DISCLAIMER

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FOOTER_RE = re.compile(r"^Last updated from sources: (\d{4}-\d{2}-\d{2})$")
_WHITESPACE_RE = re.compile(r"\s")


def _validate_https_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("URL must be a non-empty string.")
    if _WHITESPACE_RE.search(value):
        raise ValueError("URL must not contain whitespace.")
    parsed = urlsplit(value)
    if parsed.scheme != "https":
        raise ValueError("URL must use the https:// scheme.")
    hostname = parsed.hostname
    if not hostname or "." not in hostname:
        raise ValueError("URL must contain a valid hostname.")
    return value


def _validate_iso_date(value: str) -> str:
    if not _ISO_DATE_RE.match(value):
        raise ValueError("Date must match YYYY-MM-DD format.")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date: {value!r}") from exc
    return value


def _validate_footer(value: str) -> str:
    match = _FOOTER_RE.match(value)
    if not match:
        raise ValueError("Footer must match 'Last updated from sources: YYYY-MM-DD'.")
    _validate_iso_date(match.group(1))
    return value


HttpsUrl = Annotated[str, AfterValidator(_validate_https_url)]
IsoDateStr = Annotated[str, AfterValidator(_validate_iso_date)]
FooterStr = Annotated[str, AfterValidator(_validate_footer)]


class SourceAuthority(StrEnum):
    AMC = "AMC"
    AMFI = "AMFI"
    SEBI = "SEBI"
    REFERENCE = "REFERENCE"


class DocType(StrEnum):
    SCHEME_PAGE = "scheme_page"
    FACTSHEET = "factsheet"
    SID_KIM = "sid_kim"
    FAQ = "faq"
    HOW_TO = "how_to"


class ParserType(StrEnum):
    HTML = "html"
    PDF = "pdf"


class QueryRoute(StrEnum):
    FACTUAL_SCHEME = "FACTUAL_SCHEME"
    FACTUAL_GENERAL = "FACTUAL_GENERAL"
    PERFORMANCE_QUERY = "PERFORMANCE_QUERY"
    ADVISORY_OR_OPINION = "ADVISORY_OR_OPINION"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"


class ResponseType(StrEnum):
    FACTUAL = "FACTUAL"
    REFUSAL_ADVISORY = "REFUSAL_ADVISORY"
    REDIRECT_PERFORMANCE = "REDIRECT_PERFORMANCE"
    REFUSAL_PII = "REFUSAL_PII"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"
    ABSTENTION = "ABSTENTION"
    CLARIFICATION = "CLARIFICATION"


class HealthStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    UNREADY = "unready"


# --- Manifest & Ingestion Models ---


class SchemeDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scheme_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    amc: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    factsheet_url: HttpsUrl
    reference_url: HttpsUrl | None = None


class SourceEntry(BaseModel):
    """Curated document entry in `data/sources.yaml`.

    Supports single-scheme (`scheme_id`), multi-scheme (`scheme_ids`, e.g. monthly factsheet PDFs),
    or general MF documents (both empty/None) per DES-09.
    """

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1)
    scheme_id: str | None = None
    scheme_ids: list[str] = Field(default_factory=list)
    authority: SourceAuthority
    doc_type: DocType
    topics: list[str] = Field(default_factory=list)
    url: HttpsUrl
    parser: ParserType
    active: bool = True

    @model_validator(mode="after")
    def _normalize_scheme_ids(self) -> SourceEntry:
        combined: list[str] = []
        if self.scheme_id:
            combined.append(self.scheme_id)
        for sid in self.scheme_ids:
            if sid and sid not in combined:
                combined.append(sid)
        self.scheme_ids = combined
        if len(combined) == 1:
            self.scheme_id = combined[0]
        elif len(combined) > 1:
            self.scheme_id = None
        return self


class SourceManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowlist_domains: list[str] = Field(min_length=1)
    allow_reference_groww: bool = False
    schemes: list[SchemeDefinition] = Field(min_length=1)
    sources: list[SourceEntry] = Field(min_length=1)

    @field_validator("allowlist_domains")
    @classmethod
    def _normalize_allowlist(cls, domains: list[str]) -> list[str]:
        cleaned = [d.strip().lower() for d in domains if d.strip()]
        if not cleaned:
            raise ValueError("allowlist_domains must contain at least one valid hostname.")
        return cleaned

    @model_validator(mode="after")
    def _validate_references(self) -> SourceManifest:
        scheme_ids = [s.scheme_id for s in self.schemes]
        if len(scheme_ids) != len(set(scheme_ids)):
            raise ValueError("Duplicate scheme_id found in manifest.")

        source_ids = [src.source_id for src in self.sources]
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("Duplicate source_id found in manifest.")

        known_schemes = set(scheme_ids)
        for src in self.sources:
            unknown = [sid for sid in src.scheme_ids if sid not in known_schemes]
            if unknown:
                raise ValueError(
                    f"Source '{src.source_id}' references unknown scheme_id(s): {unknown}"
                )
        return self


class FetchResult(BaseModel):
    """Raw fetch snapshot written under `data/raw/`."""

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1)
    url: HttpsUrl
    final_url: HttpsUrl
    content_type: Literal["html", "pdf", "other"]
    content_hash: str = Field(min_length=1)
    fetched_at: IsoDateStr
    cache_path: str = Field(min_length=1)
    byte_size: int = Field(ge=0)
    from_cache: bool = False


class ParsedDocument(BaseModel):
    """Normalized Markdown/text produced by the HTML or PDF parser."""

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1)
    url: HttpsUrl
    parser: ParserType
    text: str = Field(min_length=1)
    title: str | None = None
    text_hash: str = Field(min_length=1)


class ProcessedDocument(BaseModel):
    """Clean RAG-ready document stored under ``data/processed/``.

    Chunking reads only from this record (never raw HTML/PDF bytes or URLs).
    """

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1)
    scheme_id: str | None = None
    scheme_ids: list[str] = Field(default_factory=list)
    authority: SourceAuthority
    doc_type: DocType
    topics: list[str] = Field(default_factory=list)
    url: HttpsUrl
    parser: ParserType
    title: str | None = None
    text: str = Field(min_length=1)
    text_hash: str = Field(min_length=1)
    content_hash: str = Field(min_length=1)
    fetched_at: IsoDateStr


class DocumentRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1)
    scheme_id: str | None = None
    authority: SourceAuthority
    doc_type: DocType
    url: HttpsUrl
    content_hash: str = Field(min_length=1)
    fetched_at: IsoDateStr
    last_checked_at: IsoDateStr
    document_date: IsoDateStr | None = None


class ChunkRecord(BaseModel):
    """Indexed text unit produced by the chunker from a processed document.

    Provenance fields (``authority``, ``source_url``, ``fetched_at``) are carried
    from ``data/processed/*/meta.json`` for embedding metadata; SQLite may still
    store URL/date on the parent ``documents`` row and join at retrieval time.
    """

    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    scheme_id: str | None = None
    section_title: str | None = None
    topics: list[str] = Field(default_factory=list)
    content: str = Field(min_length=1)
    token_count: int = Field(gt=0)
    authority: SourceAuthority | None = None
    source_url: HttpsUrl | None = None
    fetched_at: IsoDateStr | None = None


# --- Retrieval, Routing & Generation Models ---


class RetrievedChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk: ChunkRecord
    source_url: HttpsUrl
    fetched_at: IsoDateStr
    vector_score: float | None = None
    bm25_score: float | None = None
    rrf_score: float = Field(ge=0.0)


class RouteDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: QueryRoute
    scheme_ids: list[str] = Field(default_factory=list)
    topic: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    reason: str | None = None


class GeneratedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sufficient_evidence: bool
    answer: str = ""
    cited_chunk_id: str | None = None

    @model_validator(mode="after")
    def _validate_evidence_consistency(self) -> GeneratedAnswer:
        if self.sufficient_evidence:
            if not self.answer.strip():
                raise ValueError("answer must be non-empty when sufficient_evidence is True.")
            if not self.cited_chunk_id or not self.cited_chunk_id.strip():
                raise ValueError(
                    "cited_chunk_id must be provided when sufficient_evidence is True."
                )
        return self


class ValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    violations: list[str] = Field(default_factory=list)


# --- REST API Models ---


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(max_length=500)

    @field_validator("query")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Query must not be empty or whitespace-only.")
        return value


class ChatResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1)
    source_url: HttpsUrl
    source_label: str = Field(min_length=1)
    footer: FooterStr
    response_type: ResponseType
    disclaimer: Literal["Facts-only. No investment advice."] = DISCLAIMER


class ConfigResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disclaimer: Literal["Facts-only. No investment advice."] = DISCLAIMER
    welcome_message: str = Field(min_length=1)
    example_questions: list[str] = Field(min_length=3, max_length=3)
    supported_schemes: list[str] = Field(min_length=1)
    corpus_last_updated: IsoDateStr | None = None

    @field_validator("example_questions")
    @classmethod
    def _validate_examples(cls, questions: list[str]) -> list[str]:
        if any(not q.strip() for q in questions):
            raise ValueError("All example questions must be non-empty.")
        return questions


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: HealthStatus
    index_ready: bool
    document_count: int = Field(ge=0)
    chunk_count: int = Field(ge=0)
    corpus_last_updated: IsoDateStr | None = None
