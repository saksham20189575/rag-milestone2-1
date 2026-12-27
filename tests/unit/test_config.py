"""Unit tests for application settings and secret-safe startup validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from src.config import (
    DEFAULT_ALLOWLIST_DOMAINS,
    DISCLAIMER,
    ConfigurationError,
    Settings,
)


def test_disclaimer_constant_matches_problem_statement() -> None:
    assert DISCLAIMER == "Facts-only. No investment advice."
    settings = Settings(_env_file=None)
    assert settings.disclaimer == "Facts-only. No investment advice."


def test_default_allowlist_is_groww_only() -> None:
    settings = Settings(_env_file=None)
    assert settings.allow_reference_groww is True
    assert settings.effective_allowlist_domains == frozenset(DEFAULT_ALLOWLIST_DOMAINS)
    assert settings.effective_allowlist_domains == frozenset({"groww.in", "www.groww.in"})
    assert "hdfcfund.com" not in settings.effective_allowlist_domains
    assert "sebi.gov.in" not in settings.effective_allowlist_domains
    # Policy citation hosts are available for AMFI/SEBI refusal links (DES-08).
    assert "sebi.gov.in" in settings.citation_allowlist_domains
    assert "amfiindia.com" in settings.citation_allowlist_domains


def test_default_embedding_is_local_bge() -> None:
    settings = Settings(_env_file=None, llm_provider="mock")
    assert settings.embedding_provider == "bge"
    assert settings.embedding_model == "BAAI/bge-small-en-v1.5"
    # Local BGE does not require an API key.
    settings.validate_provider_secrets()


def test_default_llm_is_groq_gpt_oss() -> None:
    settings = Settings(_env_file=None)
    assert settings.llm_provider == "groq"
    assert settings.llm_model == "openai/gpt-oss-120b"
    assert settings.llm_rpm_limit == 10
    assert settings.llm_rpd_limit == 100
    assert settings.min_rrf_score == pytest.approx(0.01)


def test_groq_accepts_groq_api_key_or_llm_api_key() -> None:
    via_groq = Settings(_env_file=None, llm_provider="groq", groq_api_key="gsk-test")
    via_groq.validate_provider_secrets()
    assert via_groq.effective_llm_api_key is not None

    via_llm = Settings(_env_file=None, llm_provider="groq", llm_api_key="gsk-fallback")
    via_llm.validate_provider_secrets()

    missing = Settings(_env_file=None, llm_provider="groq", groq_api_key=None, llm_api_key=None)
    with pytest.raises(ConfigurationError) as exc_info:
        missing.validate_provider_secrets()
    assert "GROQ_API_KEY" in str(exc_info.value)


def test_settings_loads_from_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        (
            "LLM_PROVIDER=ollama\n"
            "LLM_MODEL=llama3.2\n"
            "EMBEDDING_PROVIDER=bge\n"
            "EMBEDDING_MODEL=BAAI/bge-large-en-v1.5\n"
            "ALLOW_REFERENCE_GROWW=true\n"
            "RETRIEVAL_TOP_K=5\n"
            "RETRIEVAL_CANDIDATE_K=12\n"
            "MIN_VECTOR_SIMILARITY=0.4\n"
            "MAX_QUERY_LENGTH=400\n"
            "FOOTER_TIMEZONE=UTC\n"
        ),
        encoding="utf-8",
    )

    settings = Settings(_env_file=env_file)
    assert settings.llm_provider == "ollama"
    assert settings.llm_model == "llama3.2"
    assert settings.embedding_provider == "bge"
    assert settings.embedding_model == "BAAI/bge-large-en-v1.5"
    assert settings.allow_reference_groww is True
    assert settings.retrieval_top_k == 5
    assert settings.retrieval_candidate_k == 12
    assert settings.min_vector_similarity == pytest.approx(0.4)
    assert settings.max_query_length == 400
    assert settings.footer_timezone == "UTC"


def test_validate_provider_secrets_fails_fast_without_leaking_secrets() -> None:
    settings = Settings(
        _env_file=None,
        llm_provider="openai",
        llm_api_key="sk-super-secret-value-123",
        embedding_provider="openai",
        embedding_api_key=None,
    )

    with pytest.raises(ConfigurationError) as exc_info:
        settings.validate_provider_secrets()

    message = str(exc_info.value)
    assert "EMBEDDING_API_KEY" in message
    assert "sk-super-secret-value-123" not in message
    assert "sk-super-secret-value-123" not in repr(settings)


def test_validate_provider_secrets_allows_local_and_mock_providers() -> None:
    for provider in ("ollama", "mock"):
        settings = Settings(
            _env_file=None,
            llm_provider=provider,
            embedding_provider=provider,
            llm_api_key=None,
            embedding_api_key=None,
        )
        settings.validate_provider_secrets()


def test_validate_provider_secrets_passes_when_cloud_keys_present() -> None:
    settings = Settings(
        _env_file=None,
        llm_provider="openai",
        llm_api_key="sk-test-llm",
        embedding_provider="gemini",
        embedding_api_key="gm-test-embed",
    )
    settings.validate_provider_secrets()


def test_invalid_retrieval_bounds_and_timezone_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, retrieval_top_k=10, retrieval_candidate_k=5)

    with pytest.raises(ValidationError):
        Settings(_env_file=None, footer_timezone="Not/A_Real_Zone")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_temperature=0.5)


def test_derived_index_paths() -> None:
    settings = Settings(_env_file=None, index_dir=Path("tmp/idx"))
    assert settings.sqlite_db_path == Path("tmp/idx/metadata.db")
    assert settings.chroma_dir == Path("tmp/idx/chroma")
    assert settings.bm25_index_path == Path("tmp/idx/bm25.pkl")
