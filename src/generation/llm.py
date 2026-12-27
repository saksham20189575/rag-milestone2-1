"""Provider-agnostic LLM and embedding interfaces.

Local BGE embeddings power retrieval. Chat completions default to Groq
``openai/gpt-oss-120b`` with in-process RPM/RPD throttling.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Sequence
from zoneinfo import ZoneInfo

import httpx

from src.config import (
    BGE_DIMENSIONS,
    BGE_QUERY_INSTRUCTION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_GROQ_BASE_URL,
    DEFAULT_LLM_MODEL,
    Settings,
    get_settings,
)

__all__ = [
    "BGE_QUERY_INSTRUCTION",
    "BgeEmbeddingProvider",
    "EmbeddingError",
    "EmbeddingProvider",
    "GroqLLMProvider",
    "LLMError",
    "LLMProvider",
    "LLMRateLimitError",
    "MockEmbeddingProvider",
    "MockLLMProvider",
    "get_embedding_provider",
    "get_llm_provider",
    "l2_normalize",
    "resolve_embedding_dimension",
]

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r"\s+")
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


class EmbeddingError(RuntimeError):
    """Raised when embeddings cannot be produced."""


class LLMError(RuntimeError):
    """Raised when a chat completion fails."""


class LLMRateLimitError(LLMError):
    """Raised on HTTP 429 or exhausted local RPM/RPD budgets."""


def l2_normalize(vector: Sequence[float]) -> list[float]:
    """Return an L2-normalized copy of *vector* (zero vectors stay zero)."""
    norm = math.sqrt(sum(float(x) * float(x) for x in vector))
    if norm <= 0.0:
        return [float(x) for x in vector]
    return [float(x) / norm for x in vector]


def resolve_embedding_dimension(model_name: str) -> int | None:
    """Known BGE dimensions, or ``None`` when the model must report its own size."""
    return BGE_DIMENSIONS.get(model_name)


class EmbeddingProvider(ABC):
    """Embed documents (no instruction prefix) and queries (BGE instruction)."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        raise NotImplementedError

    @property
    @abstractmethod
    def dimension(self) -> int:
        raise NotImplementedError

    @abstractmethod
    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed chunk/document bodies (raw text, no instruction prefix)."""

    @abstractmethod
    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed search queries (applies the BGE query instruction when applicable)."""


class BgeEmbeddingProvider(EmbeddingProvider):
    """Local ``sentence-transformers`` BGE embedder (small or large)."""

    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        *,
        device: str | None = None,
        normalize: bool = True,
        batch_size: int = 32,
        model: Any | None = None,
    ) -> None:
        self._model_name = model_name
        self._normalize = normalize
        self._batch_size = batch_size
        self._device = device
        self._model = model
        expected = resolve_embedding_dimension(model_name)
        if model is not None:
            self._dimension = int(_st_embedding_dim(model))
        elif expected is not None:
            self._dimension = expected
        else:
            # Lazy-load only when dimension is unknown.
            self._dimension = int(_st_embedding_dim(self._load_model()))

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimension(self) -> int:
        return self._dimension

    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:  # pragma: no cover - exercised when dep missing
            raise EmbeddingError(
                "sentence-transformers is required for embedding_provider='bge'. "
                "Install project dependencies (e.g. `uv sync`)."
            ) from exc
        logger.info("Loading BGE embedding model %s", self._model_name)
        kwargs: dict[str, Any] = {}
        if self._device:
            kwargs["device"] = self._device
        self._model = SentenceTransformer(self._model_name, **kwargs)
        self._dimension = int(_st_embedding_dim(self._model))
        expected = resolve_embedding_dimension(self._model_name)
        if expected is not None and self._dimension != expected:
            raise EmbeddingError(
                f"Model {self._model_name!r} reported dimension {self._dimension}, "
                f"expected {expected}."
            )
        return self._model

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._encode(list(texts), is_query=False)

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        prefixed = [f"{BGE_QUERY_INSTRUCTION}{text}" for text in texts]
        return self._encode(prefixed, is_query=True)

    def _encode(self, texts: list[str], *, is_query: bool) -> list[list[float]]:
        if not texts:
            return []
        model = self._load_model()
        vectors = model.encode(
            texts,
            batch_size=self._batch_size,
            convert_to_numpy=True,
            normalize_embeddings=self._normalize,
            show_progress_bar=False,
        )
        result = [[float(x) for x in row] for row in vectors]
        if result and len(result[0]) != self._dimension:
            raise EmbeddingError(
                f"Unexpected embedding width {len(result[0])} "
                f"(expected {self._dimension}) for model {self._model_name!r}."
            )
        logger.debug(
            "Embedded %s %s with %s (dim=%s)",
            len(result),
            "queries" if is_query else "documents",
            self._model_name,
            self._dimension,
        )
        return result


class MockEmbeddingProvider(EmbeddingProvider):
    """Deterministic hash-based embeddings for unit tests (no model download)."""

    def __init__(self, *, model_name: str = "mock-bge", dimension: int = 32) -> None:
        if dimension < 8:
            raise ValueError("Mock embedding dimension must be >= 8.")
        self._model_name = model_name
        self._dimension = dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text, query=False) for text in texts]

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text, query=True) for text in texts]

    def _embed_one(self, text: str, *, query: bool) -> list[float]:
        seed = f"{'q:' if query else 'd:'}{text}"
        digest = hashlib.sha256(seed.encode("utf-8")).digest()
        raw: list[float] = []
        while len(raw) < self._dimension:
            for byte in digest:
                raw.append((byte / 255.0) * 2.0 - 1.0)
                if len(raw) >= self._dimension:
                    break
            digest = hashlib.sha256(digest).digest()
        # Mix in a few lexical tokens so BM25-aligned terms also nudge dense space.
        tokens = _WHITESPACE_RE.split(text.lower())
        for index, token in enumerate(tokens[: self._dimension]):
            bucket = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16) % self._dimension
            raw[bucket] += 0.15 + (0.01 * (index % 7))
        return l2_normalize(raw[: self._dimension])


class LLMProvider(ABC):
    """Chat completion interface returning parsed JSON objects."""

    @abstractmethod
    def complete_json(self, *, system: str, user: str) -> dict[str, Any]:
        raise NotImplementedError


class MockLLMProvider(LLMProvider):
    """Deterministic JSON responder for unit tests and offline router Stage 2."""

    def __init__(
        self,
        response: dict[str, Any] | None = None,
        *,
        responses: Sequence[dict[str, Any] | BaseException] | None = None,
    ) -> None:
        self._response = response or {
            "route": "OUT_OF_SCOPE",
            "scheme_ids": [],
            "topic": None,
            "confidence": 0.5,
            "reason": "mock_default",
        }
        self._queue: deque[dict[str, Any] | BaseException] = deque(responses or [])
        self.calls: list[dict[str, str]] = []

    def complete_json(self, *, system: str, user: str) -> dict[str, Any]:
        self.calls.append({"system": system, "user": user})
        if self._queue:
            item = self._queue.popleft()
            if isinstance(item, BaseException):
                raise item
            return dict(item)
        return dict(self._response)

    def set_response(self, response: dict[str, Any]) -> None:
        self._response = dict(response)
        self._queue.clear()

    def enqueue(self, *items: dict[str, Any] | BaseException) -> None:
        self._queue.extend(items)


class _RateLimiter:
    """In-process token-bucket style RPM/RPD guard (soft-fail, no busy retry)."""

    def __init__(
        self,
        *,
        rpm_limit: int,
        rpd_limit: int,
        timezone_name: str = "UTC",
    ) -> None:
        self.rpm_limit = rpm_limit
        self.rpd_limit = rpd_limit
        self._tz_name = timezone_name
        self._lock = threading.Lock()
        self._request_times: deque[float] = deque()
        self._day_key: str | None = None
        self._day_count = 0

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            day = self._today_key()
            if self._day_key != day:
                self._day_key = day
                self._day_count = 0
            if self._day_count >= self.rpd_limit:
                raise LLMRateLimitError(
                    f"Local daily LLM request budget exhausted ({self.rpd_limit}/day)."
                )

            cutoff = now - 60.0
            while self._request_times and self._request_times[0] < cutoff:
                self._request_times.popleft()
            if len(self._request_times) >= self.rpm_limit:
                raise LLMRateLimitError(
                    f"Local per-minute LLM request budget exhausted ({self.rpm_limit}/min)."
                )

            # Pace toward ~RPM evenly (≈6s at 10 RPM) without sleeping in tests when free.
            if self._request_times:
                min_interval = 60.0 / float(self.rpm_limit)
                wait = min_interval - (now - self._request_times[-1])
                if wait > 0:
                    # Release lock while sleeping so concurrent callers serialize fairly.
                    pass
                else:
                    wait = 0.0
            else:
                wait = 0.0

            if wait > 0:
                # Sleep outside the tight accounting window by re-checking after wake.
                release_and_sleep = wait
            else:
                release_and_sleep = 0.0

            if release_and_sleep <= 0:
                self._request_times.append(now)
                self._day_count += 1
                return

        time.sleep(release_and_sleep)
        with self._lock:
            now = time.monotonic()
            day = self._today_key()
            if self._day_key != day:
                self._day_key = day
                self._day_count = 0
            if self._day_count >= self.rpd_limit:
                raise LLMRateLimitError(
                    f"Local daily LLM request budget exhausted ({self.rpd_limit}/day)."
                )
            cutoff = now - 60.0
            while self._request_times and self._request_times[0] < cutoff:
                self._request_times.popleft()
            if len(self._request_times) >= self.rpm_limit:
                raise LLMRateLimitError(
                    f"Local per-minute LLM request budget exhausted ({self.rpm_limit}/min)."
                )
            self._request_times.append(now)
            self._day_count += 1

    def _today_key(self) -> str:
        try:
            tz = ZoneInfo(self._tz_name)
        except Exception:
            tz = timezone.utc
        return datetime.now(tz).date().isoformat()


class GroqLLMProvider(LLMProvider):
    """Groq OpenAI-compatible chat completions with JSON parsing and rate limits."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_LLM_MODEL,
        base_url: str = DEFAULT_GROQ_BASE_URL,
        temperature: float = 0.0,
        timeout_seconds: float = 60.0,
        rpm_limit: int = 10,
        rpd_limit: int = 100,
        timezone_name: str = "Asia/Kolkata",
        client: httpx.Client | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise LLMError("Groq API key is required.")
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.temperature = temperature
        self.timeout_seconds = timeout_seconds
        self._api_key = api_key
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_seconds)
        self._limiter = _RateLimiter(
            rpm_limit=rpm_limit,
            rpd_limit=rpd_limit,
            timezone_name=timezone_name,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def complete_json(self, *, system: str, user: str) -> dict[str, Any]:
        self._limiter.acquire()
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"
        try:
            response = self._client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise LLMError(f"Groq request failed: {exc.__class__.__name__}") from exc

        if response.status_code == 429:
            raise LLMRateLimitError("Groq API rate limit (HTTP 429).")
        if response.status_code >= 400:
            raise LLMError(f"Groq API error HTTP {response.status_code}.")

        try:
            body = response.json()
        except ValueError as exc:
            raise LLMError("Groq response was not valid JSON.") from exc

        content = _extract_message_content(body)
        return _parse_json_object(content)


def _extract_message_content(body: dict[str, Any]) -> str:
    try:
        choices = body["choices"]
        message = choices[0]["message"]
        content = message.get("content")
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("Groq response missing choices[0].message.content.") from exc
    if isinstance(content, list):
        # Some models return content parts; concatenate text fragments.
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text", "")))
            elif isinstance(part, str):
                parts.append(part)
        content = "".join(parts)
    if not isinstance(content, str) or not content.strip():
        raise LLMError("Groq response content was empty.")
    return content


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.startswith("json"):
            cleaned = cleaned[4:].strip()
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        match = _JSON_OBJECT_RE.search(cleaned)
        if not match:
            raise LLMError("Model output did not contain a JSON object.") from None
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise LLMError("Model output JSON could not be parsed.") from exc
    if not isinstance(payload, dict):
        raise LLMError("Model JSON payload must be an object.")
    return payload


def _st_embedding_dim(model: Any) -> int:
    """Read embedding width from a SentenceTransformer (API-version tolerant)."""
    if hasattr(model, "get_embedding_dimension"):
        return int(model.get_embedding_dimension())
    return int(model.get_sentence_embedding_dimension())


@lru_cache(maxsize=2)
def _cached_bge(model_name: str) -> BgeEmbeddingProvider:
    return BgeEmbeddingProvider(model_name=model_name)


def get_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    """Factory for the configured embedding backend."""
    cfg = settings or get_settings()
    provider = cfg.embedding_provider
    if provider == "bge":
        return _cached_bge(cfg.embedding_model)
    if provider == "mock":
        dim = resolve_embedding_dimension(cfg.embedding_model) or 32
        return MockEmbeddingProvider(model_name=cfg.embedding_model, dimension=dim)
    raise EmbeddingError(
        f"Unsupported embedding_provider={provider!r}. "
        "Supported: 'bge' (local) and 'mock' (tests)."
    )


def get_llm_provider(settings: Settings | None = None) -> LLMProvider:
    """Factory for the configured chat LLM backend."""
    cfg = settings or get_settings()
    provider = cfg.llm_provider
    if provider == "mock":
        return MockLLMProvider()
    if provider == "groq":
        secret = cfg.effective_llm_api_key
        if secret is None or not secret.get_secret_value().strip():
            raise LLMError("GROQ_API_KEY or LLM_API_KEY is required for llm_provider='groq'.")
        base = cfg.llm_base_url or DEFAULT_GROQ_BASE_URL
        return GroqLLMProvider(
            api_key=secret.get_secret_value(),
            model=cfg.llm_model,
            base_url=base,
            temperature=cfg.llm_temperature,
            timeout_seconds=cfg.llm_timeout_seconds,
            rpm_limit=cfg.llm_rpm_limit,
            rpd_limit=cfg.llm_rpd_limit,
            timezone_name=cfg.footer_timezone,
        )
    raise LLMError(
        f"Unsupported llm_provider={provider!r}. Phase 3 supports 'groq' and 'mock'."
    )
