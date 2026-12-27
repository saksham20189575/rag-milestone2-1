"""Online query pipeline: PII → router → retrieve → Groq JSON → cite → validate."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Sequence
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from src.config import Settings, get_settings
from src.generation.llm import (
    LLMError,
    LLMProvider,
    LLMRateLimitError,
    get_llm_provider,
)
from src.generation.prompts import (
    DEFAULT_AMFI_EDUCATION_URL,
    DEFAULT_OUT_OF_SCOPE_URL,
    GROUNDED_RAG_SYSTEM_PROMPT,
    build_abstention_response,
    build_advisory_refusal,
    build_footer,
    build_grounded_user_prompt,
    build_out_of_scope_response,
    build_performance_redirect,
    build_pii_refusal,
    build_scheme_disambiguation,
    build_stricter_retry_system_prompt,
    source_label_for_url,
)
from src.guardrails.pii import detect
from src.guardrails.router import IntentRouter
from src.guardrails.validator import validate_response
from src.ingestion.manifest import load_manifest
from src.retrieval.retriever import HybridRetriever, RetrievalResult
from src.retrieval.store import IndexStore
from src.schemas import (
    ChatResponse,
    GeneratedAnswer,
    QueryRoute,
    ResponseType,
    RetrievedChunk,
    SchemeDefinition,
    SourceManifest,
)

__all__ = ["AnswerSynthesizer"]

logger = logging.getLogger(__name__)


class AnswerSynthesizer:
    """Orchestrates guardrails, hybrid retrieval, and grounded generation."""

    def __init__(
        self,
        *,
        store: IndexStore,
        retriever: HybridRetriever | None = None,
        router: IntentRouter | None = None,
        llm: LLMProvider | None = None,
        settings: Settings | None = None,
        manifest: SourceManifest | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.store = store
        self.manifest = manifest or load_manifest(
            self.settings.manifest_path,
            settings=self.settings,
        )
        self.retriever = retriever or HybridRetriever(store, settings=self.settings)
        self.llm = llm or get_llm_provider(self.settings)
        self.router = router or IntentRouter.from_manifest(
            self.manifest,
            llm=self.llm,
            use_llm=True,
        )
        self._schemes_by_id = {s.scheme_id: s for s in self.manifest.schemes}

    def handle(self, query: str) -> ChatResponse:
        """Run the full online pipeline for a single user query."""
        cleaned = (query or "").strip()
        if not cleaned:
            return self._abstain(
                source_url=DEFAULT_OUT_OF_SCOPE_URL,
                last_updated=self._footer_date(),
            )

        if len(cleaned) > self.settings.max_query_length:
            cleaned = cleaned[: self.settings.max_query_length]

        # 1) PII gate — never log the matched value.
        pii_hits = detect(cleaned)
        if pii_hits:
            logger.info("PII blocked category=%s", pii_hits[0].category.value)
            return build_pii_refusal(self._footer_date())

        # 2) Intent / policy router.
        decision = self.router.classify(cleaned)
        logger.info(
            "route=%s schemes=%s topic=%s reason=%s",
            decision.route.value,
            decision.scheme_ids,
            decision.topic,
            decision.reason,
        )

        if decision.route == QueryRoute.ADVISORY_OR_OPINION:
            return build_advisory_refusal(DEFAULT_AMFI_EDUCATION_URL, self._footer_date())

        if decision.route == QueryRoute.PERFORMANCE_QUERY:
            scheme = self._primary_scheme(decision.scheme_ids)
            return build_performance_redirect(scheme, self._footer_date())

        if decision.route == QueryRoute.OUT_OF_SCOPE:
            return build_out_of_scope_response(self._footer_date())

        if decision.route == QueryRoute.FACTUAL_SCHEME:
            if len(decision.scheme_ids) == 0:
                return build_scheme_disambiguation(
                    self._footer_date(),
                    scheme_names=[s.name for s in self.manifest.schemes],
                )
            if len(decision.scheme_ids) > 1:
                # One citation max — do not retrieve across schemes.
                return build_advisory_refusal(
                    DEFAULT_AMFI_EDUCATION_URL,
                    self._footer_date(),
                )

        if decision.route not in {
            QueryRoute.FACTUAL_SCHEME,
            QueryRoute.FACTUAL_GENERAL,
        }:
            return build_out_of_scope_response(self._footer_date())

        # 3) Hybrid retrieval (scheme + topic filters).
        retrieval = self.retriever.search(cleaned, decision)
        if retrieval.abstain or not retrieval.chunks:
            return self._abstain_for_decision(decision, retrieval)

        # 4–6) Generate → cite from SQLite metadata → validate (one retry).
        return self._generate_and_validate(cleaned, decision.topic, retrieval.chunks)

    def _generate_and_validate(
        self,
        query: str,
        topic: str | None,
        chunks: list[RetrievedChunk],
    ) -> ChatResponse:
        allowed_ids = {item.chunk.chunk_id for item in chunks}
        user_prompt = build_grounded_user_prompt(query, chunks, topic=topic)
        system_prompt = GROUNDED_RAG_SYSTEM_PROMPT

        for attempt in range(2):
            try:
                raw = self.llm.complete_json(system=system_prompt, user=user_prompt)
            except LLMRateLimitError:
                logger.warning("LLM rate limited; returning abstention fallback.")
                return self._abstain_from_chunks(chunks)
            except LLMError:
                logger.exception("LLM generation failed")
                return self._abstain_from_chunks(chunks)

            generated = self._parse_generated(raw)
            if generated is None or not generated.sufficient_evidence:
                return self._abstain_from_chunks(chunks)
            if generated.cited_chunk_id not in allowed_ids:
                logger.info(
                    "Rejecting hallucinated cited_chunk_id=%s",
                    generated.cited_chunk_id,
                )
                return self._abstain_from_chunks(chunks)

            cited = next(c for c in chunks if c.chunk.chunk_id == generated.cited_chunk_id)
            # Application-owned citation & footer (never from the LLM).
            source_url, fetched_at = self._resolve_citation(cited)
            response = ChatResponse(
                answer=generated.answer.strip(),
                source_url=source_url,
                source_label=source_label_for_url(source_url),
                footer=build_footer(fetched_at),
                response_type=ResponseType.FACTUAL,
            )
            validation = validate_response(
                response,
                allowlist_domains=self.settings.citation_allowlist_domains,
                max_sentences=self.settings.max_answer_sentences,
            )
            if validation.passed:
                return response

            logger.info(
                "Validator failed attempt=%s violations=%s",
                attempt + 1,
                validation.violations,
            )
            if attempt == 0:
                system_prompt = build_stricter_retry_system_prompt(validation.violations)
                continue
            break

        return self._abstain_from_chunks(chunks)

    def _parse_generated(self, raw: dict) -> GeneratedAnswer | None:
        try:
            return GeneratedAnswer.model_validate(raw)
        except ValidationError:
            logger.info("GeneratedAnswer validation failed for LLM payload")
            return None

    def _resolve_citation(self, cited: RetrievedChunk) -> tuple[str, str]:
        """Prefer live SQLite document provenance; fall back to chunk metadata."""
        document = self.store.get_document(cited.chunk.source_id)
        if document is not None:
            return document.url, document.fetched_at
        return cited.source_url, cited.fetched_at

    def _abstain_for_decision(
        self,
        decision,
        retrieval: RetrievalResult,
    ) -> ChatResponse:
        scheme = self._primary_scheme(decision.scheme_ids)
        if scheme is not None:
            url = scheme.factsheet_url
        else:
            url = DEFAULT_AMFI_EDUCATION_URL
        last_updated = self.store.corpus_last_updated() or self._footer_date()
        logger.info("Abstaining reason=%s", retrieval.reason)
        return build_abstention_response(url, last_updated)

    def _abstain_from_chunks(self, chunks: Sequence[RetrievedChunk]) -> ChatResponse:
        if chunks:
            url, fetched_at = self._resolve_citation(chunks[0])
            return build_abstention_response(url, fetched_at)
        return self._abstain(
            source_url=DEFAULT_AMFI_EDUCATION_URL,
            last_updated=self._footer_date(),
        )

    def _abstain(self, *, source_url: str, last_updated: str) -> ChatResponse:
        return build_abstention_response(source_url, last_updated)

    def _primary_scheme(self, scheme_ids: Sequence[str]) -> SchemeDefinition | None:
        for scheme_id in scheme_ids:
            scheme = self._schemes_by_id.get(scheme_id)
            if scheme is not None:
                return scheme
        return None

    def _footer_date(self) -> str:
        corpus = self.store.corpus_last_updated()
        if corpus:
            return corpus
        try:
            tz = ZoneInfo(self.settings.footer_timezone)
        except Exception:
            tz = ZoneInfo("UTC")
        return datetime.now(tz).date().isoformat()
