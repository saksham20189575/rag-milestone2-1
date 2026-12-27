"""FastAPI app: config, chat, health, and FundFacts static UI."""

from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import AsyncIterator, Callable

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from src.config import DISCLAIMER, Settings, get_settings
from src.generation.synthesizer import AnswerSynthesizer
from src.ingestion.manifest import load_manifest
from src.retrieval.store import IndexStore
from src.schemas import (
    ChatRequest,
    ChatResponse,
    ConfigResponse,
    HealthResponse,
    HealthStatus,
)

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

WELCOME_MESSAGE = (
    "Ask factual questions about HDFC mutual fund schemes. "
    "Answers are short, source-backed, and never investment advice."
)

EXAMPLE_QUESTIONS = (
    "What is the expense ratio of HDFC Mid Cap Fund Direct Growth?",
    "What is the exit load for HDFC Small Cap Fund Direct Growth?",
    "How do I download a mutual fund capital gains statement?",
)

# Basic per-IP chat rate limit (sliding window).
CHAT_RATE_LIMIT = 20
CHAT_RATE_WINDOW_SECONDS = 60.0


class RateLimiter:
    """Thread-safe sliding-window rate limiter keyed by client IP."""

    def __init__(self, *, limit: int, window_seconds: float) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                return False
            bucket.append(now)
            return True


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class TelemetryMiddleware(BaseHTTPMiddleware):
    """Log anonymized operational fields only — never raw query text."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        started = time.perf_counter()
        response = await call_next(request)
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)

        if request.url.path.startswith("/api/"):
            logger.info(
                "telemetry request_id=%s route=%s status=%s latency_ms=%s "
                "scheme_id=%s response_type=%s validator_passed=%s top_retrieval_score=%s",
                request_id,
                request.url.path,
                response.status_code,
                latency_ms,
                getattr(request.state, "scheme_id", None),
                getattr(request.state, "response_type", None),
                getattr(request.state, "validator_passed", None),
                getattr(request.state, "top_retrieval_score", None),
            )
        response.headers["X-Request-Id"] = request_id
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    store = IndexStore(settings=settings)
    app.state.settings = settings
    app.state.store = store
    app.state.rate_limiter = RateLimiter(
        limit=CHAT_RATE_LIMIT,
        window_seconds=CHAT_RATE_WINDOW_SECONDS,
    )
    # Synthesizer may fail to construct if embeddings/LLM are misconfigured;
    # health still works, chat returns 503 until ready.
    try:
        app.state.synthesizer = AnswerSynthesizer(store=store, settings=settings)
    except Exception:
        logger.exception("Failed to initialize AnswerSynthesizer")
        app.state.synthesizer = None
    try:
        yield
    finally:
        store.close()


app = FastAPI(
    title="FundFacts — Mutual Fund FAQ Assistant",
    version="0.1.0",
    lifespan=lifespan,
)
app.add_middleware(TelemetryMiddleware)


def get_store(request: Request) -> IndexStore:
    store = getattr(request.app.state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="Index store unavailable.")
    return store


def get_app_settings(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


def get_synthesizer(request: Request) -> AnswerSynthesizer:
    synthesizer = getattr(request.app.state, "synthesizer", None)
    if synthesizer is None:
        raise HTTPException(status_code=503, detail="Chat pipeline unavailable.")
    return synthesizer


def get_rate_limiter(request: Request) -> RateLimiter:
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        limiter = RateLimiter(limit=CHAT_RATE_LIMIT, window_seconds=CHAT_RATE_WINDOW_SECONDS)
        request.app.state.rate_limiter = limiter
    return limiter


@app.get("/api/config", response_model=ConfigResponse)
def api_config(
    settings: Settings = Depends(get_app_settings),
    store: IndexStore = Depends(get_store),
) -> ConfigResponse:
    """UI bootstrap: disclaimer, welcome, examples, schemes, corpus date."""
    try:
        manifest = load_manifest(settings.manifest_path, settings=settings)
        schemes = [scheme.name for scheme in manifest.schemes]
    except Exception:
        logger.exception("Failed to load manifest for /api/config")
        schemes = [
            "HDFC Mid Cap Fund Direct Growth",
            "HDFC Small Cap Fund Direct Growth",
            "HDFC Large Cap Fund Direct Growth",
            "HDFC Silver ETF FoF Direct Growth",
            "HDFC Multi Cap Fund Direct Growth",
        ]

    return ConfigResponse(
        disclaimer=DISCLAIMER,
        welcome_message=WELCOME_MESSAGE,
        example_questions=list(EXAMPLE_QUESTIONS),
        supported_schemes=schemes,
        corpus_last_updated=store.corpus_last_updated(),
    )


@app.get("/api/health", response_model=HealthResponse)
def api_health(
    response: Response,
    store: IndexStore = Depends(get_store),
) -> HealthResponse:
    """Service and index readiness.

    Returns HTTP 503 when indexes are missing or misaligned so platform health
    checks (e.g. Render ``healthCheckPath``) fail closed until the corpus is usable.
    """
    document_count = store.document_count()
    chunk_count = store.chunk_count()
    corpus_last_updated = store.corpus_last_updated()
    indexes_aligned = store.counts_match() if chunk_count > 0 else False
    index_ready = chunk_count > 0 and indexes_aligned

    if chunk_count == 0:
        status = HealthStatus.UNREADY
    elif not indexes_aligned:
        status = HealthStatus.DEGRADED
    else:
        status = HealthStatus.OK

    if not index_ready:
        response.status_code = 503

    return HealthResponse(
        status=status,
        index_ready=index_ready,
        document_count=document_count,
        chunk_count=chunk_count,
        corpus_last_updated=corpus_last_updated,
    )


@app.post("/api/chat", response_model=ChatResponse)
def api_chat(
    body: ChatRequest,
    request: Request,
    synthesizer: AnswerSynthesizer = Depends(get_synthesizer),
    settings: Settings = Depends(get_app_settings),
    limiter: RateLimiter = Depends(get_rate_limiter),
) -> ChatResponse:
    """Facts-only single-turn Q&A with PII/advisory guardrails in the synthesizer."""
    if not limiter.allow(_client_ip(request)):
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please wait a moment and try again.",
        )

    query = body.query.strip()
    if len(query) > settings.max_query_length:
        raise HTTPException(
            status_code=422,
            detail=f"Query must be at most {settings.max_query_length} characters.",
        )

    response = synthesizer.handle(query)
    request.state.response_type = response.response_type.value
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/")
def serve_ui() -> FileResponse:
    index = WEB_DIR / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=404, detail="UI not found.")
    return FileResponse(index)
