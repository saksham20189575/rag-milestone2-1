"""Application settings and compliance constants."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Final, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DISCLAIMER: Final[str] = "Facts-only. No investment advice."

# Groww is the sole curated corpus host for HDFC scheme facts.
DEFAULT_ALLOWLIST_DOMAINS: Final[tuple[str, ...]] = (
    "groww.in",
    "www.groww.in",
)

GROWW_REFERENCE_DOMAINS: Final[tuple[str, ...]] = (
    "groww.in",
    "www.groww.in",
)

# Domains allowed for deterministic policy citations (AMFI/SEBI education links)
# even when the curated corpus allowlist is Groww-only (DES-08).
POLICY_CITATION_DOMAINS: Final[tuple[str, ...]] = (
    "amfiindia.com",
    "www.amfiindia.com",
    "sebi.gov.in",
    "www.sebi.gov.in",
)

ProviderName = Literal["openai", "gemini", "ollama", "mock", "bge", "groq"]
CLOUD_PROVIDERS: Final[frozenset[str]] = frozenset({"openai", "gemini", "groq"})
DEFAULT_LLM_PROVIDER: Final[ProviderName] = "groq"
DEFAULT_LLM_MODEL: Final[str] = "openai/gpt-oss-120b"
DEFAULT_GROQ_BASE_URL: Final[str] = "https://api.groq.com/openai/v1"
DEFAULT_EMBEDDING_PROVIDER: Final[ProviderName] = "bge"
DEFAULT_EMBEDDING_MODEL: Final[str] = "BAAI/bge-small-en-v1.5"
BGE_QUERY_INSTRUCTION: Final[str] = (
    "Represent this sentence for searching relevant passages: "
)
BGE_DIMENSIONS: Final[dict[str, int]] = {
    "BAAI/bge-small-en-v1.5": 384,
    "BAAI/bge-large-en-v1.5": 1024,
}


class ConfigurationError(ValueError):
    """Raised when required runtime configuration is missing or invalid."""


class Settings(BaseSettings):
    """Centralized configuration loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Compliance constant (kept immutable on settings)
    disclaimer: Literal["Facts-only. No investment advice."] = DISCLAIMER

    # LLM configuration (Groq chat; embeddings stay on local BGE)
    llm_provider: ProviderName = DEFAULT_LLM_PROVIDER
    llm_model: str = DEFAULT_LLM_MODEL
    llm_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    llm_base_url: str | None = DEFAULT_GROQ_BASE_URL
    llm_temperature: float = Field(default=0.0, ge=0.0, le=0.0)
    llm_timeout_seconds: float = Field(default=60.0, gt=0.0)
    llm_rpm_limit: int = Field(default=10, ge=1)
    llm_rpd_limit: int = Field(default=100, ge=1)
    llm_tpm_limit: int = Field(default=8_000, ge=1)
    llm_tpd_limit: int = Field(default=200_000, ge=1)

    # Embedding configuration (local BGE by default; no cloud embedding API)
    embedding_provider: ProviderName = DEFAULT_EMBEDDING_PROVIDER
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    embedding_api_key: SecretStr | None = None
    embedding_base_url: str | None = None

    # Source allowlist policy (Groww corpus is the default ingestion source)
    allow_reference_groww: bool = True
    allowlist_domains: tuple[str, ...] = DEFAULT_ALLOWLIST_DOMAINS

    # Retrieval & guardrail thresholds
    retrieval_top_k: int = Field(default=4, ge=1, le=20)
    retrieval_candidate_k: int = Field(default=10, ge=1, le=50)
    min_vector_similarity: float = Field(default=0.35, ge=0.0, le=1.0)
    min_bm25_score: float = Field(default=0.50, ge=0.0)
    min_rrf_score: float = Field(default=0.01, ge=0.0)
    max_query_length: int = Field(default=500, ge=1, le=2000)
    max_answer_sentences: int = Field(default=3, ge=1, le=3)

    # Operational settings
    footer_timezone: str = "Asia/Kolkata"

    # Local filesystem paths
    manifest_path: Path = Path("data/sources.yaml")
    raw_data_dir: Path = Path("data/raw")
    processed_data_dir: Path = Path("data/processed")
    chunks_data_dir: Path = Path("data/chunks")
    index_dir: Path = Path("data/index")

    @field_validator("footer_timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: {value!r}") from exc
        return value

    @field_validator("allowlist_domains")
    @classmethod
    def _normalize_domains(cls, domains: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(d.strip().lower() for d in domains if d.strip())
        if not normalized:
            raise ValueError("allowlist_domains must contain at least one domain.")
        return normalized

    @model_validator(mode="after")
    def _validate_retrieval_bounds(self) -> Settings:
        if self.retrieval_candidate_k < self.retrieval_top_k:
            raise ValueError("retrieval_candidate_k must be >= retrieval_top_k.")
        return self

    @property
    def effective_allowlist_domains(self) -> frozenset[str]:
        """Return active allowlisted hostnames, including Groww only if explicitly enabled."""
        domains = set(self.allowlist_domains)
        if self.allow_reference_groww:
            domains.update(GROWW_REFERENCE_DOMAINS)
        return frozenset(domains)

    @property
    def citation_allowlist_domains(self) -> frozenset[str]:
        """Corpus allowlist plus policy citation hosts for response validation."""
        return frozenset(set(self.effective_allowlist_domains) | set(POLICY_CITATION_DOMAINS))

    @property
    def sqlite_db_path(self) -> Path:
        return self.index_dir / "metadata.db"

    @property
    def chroma_dir(self) -> Path:
        return self.index_dir / "chroma"

    @property
    def bm25_index_path(self) -> Path:
        return self.index_dir / "bm25.pkl"

    @property
    def effective_llm_api_key(self) -> SecretStr | None:
        """Prefer ``GROQ_API_KEY`` when using Groq; otherwise ``LLM_API_KEY``."""
        if self.llm_provider == "groq" and _has_secret_value(self.groq_api_key):
            return self.groq_api_key
        if _has_secret_value(self.llm_api_key):
            return self.llm_api_key
        if self.llm_provider == "groq":
            return self.groq_api_key
        return self.llm_api_key

    def validate_provider_secrets(self) -> None:
        """Fail fast if a configured cloud provider is missing its API key.

        Never prints or embeds secret values in error messages (OPS-04).
        """
        missing: list[str] = []
        if self.llm_provider in CLOUD_PROVIDERS and not _has_secret_value(
            self.effective_llm_api_key
        ):
            if self.llm_provider == "groq":
                missing.append(
                    "GROQ_API_KEY or LLM_API_KEY (required for llm_provider='groq')"
                )
            else:
                missing.append(
                    f"LLM_API_KEY (required for llm_provider='{self.llm_provider}')"
                )
        if self.embedding_provider in CLOUD_PROVIDERS and not _has_secret_value(
            self.embedding_api_key
        ):
            missing.append(
                f"EMBEDDING_API_KEY (required for embedding_provider='{self.embedding_provider}')"
            )
        if missing:
            raise ConfigurationError(
                "Missing required provider credentials: " + "; ".join(missing)
            )


def _has_secret_value(secret: SecretStr | None) -> bool:
    return secret is not None and bool(secret.get_secret_value().strip())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
