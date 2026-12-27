"""Provider-agnostic LLM adapters, prompts, and grounded answer synthesis."""

from __future__ import annotations

from typing import Any

from src.generation.llm import (
    BGE_QUERY_INSTRUCTION,
    BgeEmbeddingProvider,
    EmbeddingError,
    EmbeddingProvider,
    GroqLLMProvider,
    LLMError,
    LLMProvider,
    LLMRateLimitError,
    MockEmbeddingProvider,
    MockLLMProvider,
    get_embedding_provider,
    get_llm_provider,
    l2_normalize,
)
from src.generation.prompts import (
    DEFAULT_AMFI_EDUCATION_URL,
    DEFAULT_OUT_OF_SCOPE_URL,
    DEFAULT_SEBI_INVESTOR_URL,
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
)

# AnswerSynthesizer is loaded lazily to avoid a circular import with
# src.retrieval (retriever → generation.llm → package init → synthesizer → retriever).

__all__ = [
    "AnswerSynthesizer",
    "BGE_QUERY_INSTRUCTION",
    "DEFAULT_AMFI_EDUCATION_URL",
    "DEFAULT_OUT_OF_SCOPE_URL",
    "DEFAULT_SEBI_INVESTOR_URL",
    "GROUNDED_RAG_SYSTEM_PROMPT",
    "BgeEmbeddingProvider",
    "EmbeddingError",
    "EmbeddingProvider",
    "GroqLLMProvider",
    "LLMError",
    "LLMProvider",
    "LLMRateLimitError",
    "MockEmbeddingProvider",
    "MockLLMProvider",
    "build_abstention_response",
    "build_advisory_refusal",
    "build_footer",
    "build_grounded_user_prompt",
    "build_out_of_scope_response",
    "build_performance_redirect",
    "build_pii_refusal",
    "build_scheme_disambiguation",
    "build_stricter_retry_system_prompt",
    "get_embedding_provider",
    "get_llm_provider",
    "l2_normalize",
]


def __getattr__(name: str) -> Any:
    if name == "AnswerSynthesizer":
        from src.generation.synthesizer import AnswerSynthesizer

        return AnswerSynthesizer
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
