"""API integration tests for /api/health, /api/config, and /api/chat."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from src.api.main import CHAT_RATE_LIMIT, RateLimiter, app
from src.config import DISCLAIMER, Settings
from src.retrieval.store import IndexStore
from src.schemas import (
    ChatResponse,
    DocType,
    DocumentRecord,
    ResponseType,
    SourceAuthority,
)


@asynccontextmanager
async def _noop_lifespan(_app) -> AsyncIterator[None]:
    """Skip real IndexStore/LLM startup in unit tests."""
    yield


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        index_dir=tmp_path / "index",
        llm_provider="mock",
        embedding_provider="mock",
        max_query_length=500,
        allow_reference_groww=True,
    )


@pytest.fixture()
def store(settings: Settings) -> IndexStore:
    index = IndexStore(settings=settings)
    index.upsert_document(
        DocumentRecord(
            source_id="groww-hdfc-mid-cap",
            scheme_id="hdfc-mid-cap-fund-direct-growth",
            authority=SourceAuthority.REFERENCE,
            doc_type=DocType.SCHEME_PAGE,
            url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
            content_hash="hash-mid",
            fetched_at="2026-12-27",
            last_checked_at="2026-12-27",
        )
    )
    yield index
    index.close()


class StubSynthesizer:
    """Deterministic chat stub — never calls an LLM."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def handle(self, query: str) -> ChatResponse:
        self.calls.append(query)
        lowered = query.lower()
        if any(token in lowered for token in ("pan", "aadhaar", "otp", "@", "98765")):
            return ChatResponse(
                answer=(
                    "Please do not share personal or financial identifiers. "
                    "This assistant does not collect that information."
                ),
                source_url="https://www.sebi.gov.in/investors/investor-education.html",
                source_label="SEBI",
                footer="Last updated from sources: 2026-12-27",
                response_type=ResponseType.REFUSAL_PII,
            )
        if "should i" in lowered or "better" in lowered:
            return ChatResponse(
                answer=(
                    "This assistant provides factual scheme disclosures only and "
                    "cannot give investment advice or recommendations."
                ),
                source_url=(
                    "https://www.amfiindia.com/investor-corner/online-center/about-mutual-funds"
                ),
                source_label="AMFI",
                footer="Last updated from sources: 2026-12-27",
                response_type=ResponseType.REFUSAL_ADVISORY,
            )
        if "return" in lowered or "performance" in lowered:
            return ChatResponse(
                answer=(
                    "This assistant does not calculate or compare returns. "
                    "Please review the official scheme factsheet for performance figures."
                ),
                source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
                source_label="Groww",
                footer="Last updated from sources: 2026-12-27",
                response_type=ResponseType.REDIRECT_PERFORMANCE,
            )
        return ChatResponse(
            answer=(
                "The Total Expense Ratio for HDFC Mid Cap Fund Direct Growth is "
                "disclosed on the scheme page."
            ),
            source_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
            source_label="Groww",
            footer="Last updated from sources: 2026-12-27",
            response_type=ResponseType.FACTUAL,
        )


@pytest.fixture()
def synthesizer() -> StubSynthesizer:
    return StubSynthesizer()


@pytest.fixture()
def client(settings: Settings, store: IndexStore, synthesizer: StubSynthesizer):
    previous_lifespan = app.router.lifespan_context
    app.router.lifespan_context = _noop_lifespan
    app.state.settings = settings
    app.state.store = store
    app.state.synthesizer = synthesizer
    app.state.rate_limiter = RateLimiter(limit=CHAT_RATE_LIMIT, window_seconds=60.0)
    try:
        with TestClient(app) as test_client:
            # Re-apply after enter in case any startup hook mutates state.
            app.state.settings = settings
            app.state.store = store
            app.state.synthesizer = synthesizer
            app.state.rate_limiter = RateLimiter(
                limit=CHAT_RATE_LIMIT, window_seconds=60.0
            )
            yield test_client
    finally:
        app.router.lifespan_context = previous_lifespan


def test_health_reports_documents(client: TestClient) -> None:
    res = client.get("/api/health")
    # Unready / misaligned indexes fail closed (503) for deploy health probes.
    assert res.status_code == 503
    body = res.json()
    assert body["document_count"] >= 1
    assert body["chunk_count"] == 0
    assert body["index_ready"] is False
    assert body["status"] == "unready"
    assert body["corpus_last_updated"] == "2026-12-27"


def test_config_returns_ui_bootstrap(client: TestClient) -> None:
    res = client.get("/api/config")
    assert res.status_code == 200
    body = res.json()
    assert body["disclaimer"] == DISCLAIMER
    assert "HDFC" in body["welcome_message"]
    assert len(body["example_questions"]) == 3
    assert all(q.strip() for q in body["example_questions"])
    assert len(body["supported_schemes"]) >= 1
    assert body["corpus_last_updated"] == "2026-12-27"


def test_ui_is_served(client: TestClient) -> None:
    res = client.get("/")
    assert res.status_code == 200
    assert "FundFacts" in res.text
    assert "Facts-only. No investment advice." in res.text

    css = client.get("/static/styles.css")
    assert css.status_code == 200
    assert "--primary" in css.text

    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "/api/chat" in js.text


def test_chat_factual(client: TestClient, synthesizer: StubSynthesizer) -> None:
    res = client.post(
        "/api/chat",
        json={"query": "What is the expense ratio of HDFC Mid Cap Fund Direct Growth?"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["response_type"] == "FACTUAL"
    assert body["disclaimer"] == DISCLAIMER
    assert body["source_url"].startswith("https://")
    assert body["footer"].startswith("Last updated from sources:")
    assert synthesizer.calls


def test_chat_advisory_refusal(client: TestClient) -> None:
    res = client.post(
        "/api/chat",
        json={"query": "Should I invest in HDFC Mid Cap Fund?"},
    )
    assert res.status_code == 200
    assert res.json()["response_type"] == "REFUSAL_ADVISORY"


def test_chat_performance_redirect(client: TestClient) -> None:
    res = client.post(
        "/api/chat",
        json={"query": "What is the 3 year return of HDFC Mid Cap?"},
    )
    assert res.status_code == 200
    assert res.json()["response_type"] == "REDIRECT_PERFORMANCE"


def test_chat_pii_refusal_and_logs_have_no_pii(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    pan = "ABCDE1234F"
    with caplog.at_level(logging.INFO):
        res = client.post("/api/chat", json={"query": f"My PAN is {pan}"})
    assert res.status_code == 200
    assert res.json()["response_type"] == "REFUSAL_PII"
    joined = " ".join(record.getMessage() for record in caplog.records)
    assert pan not in joined
    assert "ABCDE1234F" not in joined


def test_chat_rejects_empty_query(client: TestClient) -> None:
    res = client.post("/api/chat", json={"query": "   "})
    assert res.status_code == 422


def test_chat_rejects_oversized_query(client: TestClient) -> None:
    res = client.post("/api/chat", json={"query": "x" * 501})
    assert res.status_code == 422


def test_chat_rate_limit(client: TestClient) -> None:
    # Force a tiny limit for this test only.
    app.state.rate_limiter = RateLimiter(limit=3, window_seconds=60.0)
    for _ in range(3):
        ok = client.post("/api/chat", json={"query": "What is the expense ratio?"})
        assert ok.status_code == 200
    blocked = client.post("/api/chat", json={"query": "What is the expense ratio?"})
    assert blocked.status_code == 429
    assert "Too many" in blocked.json()["detail"]
