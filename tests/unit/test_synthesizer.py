"""Unit tests for the grounded answer synthesizer (mocked Groq/LLM)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config import Settings
from src.generation.llm import LLMRateLimitError, MockEmbeddingProvider, MockLLMProvider
from src.generation.synthesizer import AnswerSynthesizer
from src.guardrails.router import IntentRouter
from src.retrieval.retriever import HybridRetriever
from src.retrieval.store import IndexStore
from src.schemas import (
    ChunkRecord,
    DocType,
    DocumentRecord,
    ResponseType,
    SchemeDefinition,
    SourceAuthority,
    SourceManifest,
    SourceEntry,
    ParserType,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        index_dir=tmp_path / "index",
        llm_provider="mock",
        embedding_provider="mock",
        min_vector_similarity=0.01,
        min_bm25_score=0.01,
        min_rrf_score=0.001,
        allow_reference_groww=True,
    )


def _manifest() -> SourceManifest:
    schemes = [
        SchemeDefinition(
            scheme_id="hdfc-mid-cap-fund-direct-growth",
            name="HDFC Mid Cap Fund Direct Growth",
            amc="HDFC Mutual Fund",
            aliases=["hdfc mid cap", "hdfc midcap"],
            factsheet_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
            reference_url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        ),
        SchemeDefinition(
            scheme_id="hdfc-small-cap-fund-direct-growth",
            name="HDFC Small Cap Fund Direct Growth",
            amc="HDFC Mutual Fund",
            aliases=["hdfc small cap"],
            factsheet_url="https://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth",
            reference_url="https://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth",
        ),
    ]
    sources = [
        SourceEntry(
            source_id="groww-hdfc-mid-cap",
            scheme_id="hdfc-mid-cap-fund-direct-growth",
            authority=SourceAuthority.REFERENCE,
            doc_type=DocType.SCHEME_PAGE,
            topics=["expense_ratio", "exit_load"],
            url="https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
            parser=ParserType.HTML,
        ),
        SourceEntry(
            source_id="groww-hdfc-small-cap",
            scheme_id="hdfc-small-cap-fund-direct-growth",
            authority=SourceAuthority.REFERENCE,
            doc_type=DocType.SCHEME_PAGE,
            topics=["expense_ratio", "exit_load"],
            url="https://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth",
            parser=ParserType.HTML,
        ),
    ]
    return SourceManifest(
        allowlist_domains=["groww.in", "www.groww.in"],
        allow_reference_groww=True,
        schemes=schemes,
        sources=sources,
    )


def _seed_index(store: IndexStore) -> None:
    mid_url = "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth"
    store.upsert_document(
        DocumentRecord(
            source_id="groww-hdfc-mid-cap",
            scheme_id="hdfc-mid-cap-fund-direct-growth",
            authority=SourceAuthority.REFERENCE,
            doc_type=DocType.SCHEME_PAGE,
            url=mid_url,
            content_hash="mid-hash",
            fetched_at="2026-12-27",
            last_checked_at="2026-12-27",
        ),
        text_hash="mid-text",
    )
    chunks = [
        ChunkRecord(
            chunk_id="groww-hdfc-mid-cap#expense_ratio-01",
            source_id="groww-hdfc-mid-cap",
            scheme_id="hdfc-mid-cap-fund-direct-growth",
            section_title="expense_ratio",
            topics=["expense_ratio"],
            content=(
                "[Scheme: HDFC Mid Cap Fund Direct Growth | Source: REFERENCE | "
                "Topic: expense_ratio]\nExpense ratio\n0.73%"
            ),
            token_count=16,
            authority=SourceAuthority.REFERENCE,
            source_url=mid_url,
            fetched_at="2026-12-27",
        ),
        ChunkRecord(
            chunk_id="groww-hdfc-mid-cap#exit_load-02",
            source_id="groww-hdfc-mid-cap",
            scheme_id="hdfc-mid-cap-fund-direct-growth",
            section_title="exit_load",
            topics=["exit_load"],
            content=(
                "[Scheme: HDFC Mid Cap Fund Direct Growth | Source: REFERENCE | "
                "Topic: exit_load]\nExit load of 1% if redeemed within 1 year."
            ),
            token_count=22,
            authority=SourceAuthority.REFERENCE,
            source_url=mid_url,
            fetched_at="2026-12-27",
        ),
    ]
    store.replace_source_chunks("groww-hdfc-mid-cap", chunks)
    store.embed_and_index_all(force_reembed=True)


def _build_synthesizer(
    tmp_path: Path,
    llm: MockLLMProvider,
) -> AnswerSynthesizer:
    settings = _settings(tmp_path)
    embedder = MockEmbeddingProvider(model_name="mock-bge", dimension=32)
    store = IndexStore(settings=settings, embedding_provider=embedder)
    _seed_index(store)
    manifest = _manifest()
    retriever = HybridRetriever(store, settings=settings, embedding_provider=embedder)
    router = IntentRouter.from_manifest(manifest, llm=llm, use_llm=False)
    return AnswerSynthesizer(
        store=store,
        retriever=retriever,
        router=router,
        llm=llm,
        settings=settings,
        manifest=manifest,
    )


def test_factual_answer_uses_sqlite_url_and_date(tmp_path: Path) -> None:
    llm = MockLLMProvider(
        {
            "sufficient_evidence": True,
            "answer": "HDFC Mid Cap Fund Direct Growth has an expense ratio of 0.73%.",
            "cited_chunk_id": "groww-hdfc-mid-cap#expense_ratio-01",
        }
    )
    synth = _build_synthesizer(tmp_path, llm)
    response = synth.handle("What is the expense ratio of HDFC Mid Cap Fund?")
    assert response.response_type == ResponseType.FACTUAL
    assert response.source_url == (
        "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth"
    )
    assert response.footer == "Last updated from sources: 2026-12-27"
    assert "0.73%" in response.answer
    assert "http" not in response.answer.lower()
    assert llm.calls  # generation was invoked


def test_hallucinated_chunk_id_abstains(tmp_path: Path) -> None:
    llm = MockLLMProvider(
        {
            "sufficient_evidence": True,
            "answer": "Made-up answer.",
            "cited_chunk_id": "not-a-real-chunk",
        }
    )
    synth = _build_synthesizer(tmp_path, llm)
    response = synth.handle("What is the expense ratio of HDFC Mid Cap Fund?")
    assert response.response_type == ResponseType.ABSTENTION
    assert response.source_url.startswith("https://")


def test_validator_retry_then_success(tmp_path: Path) -> None:
    llm = MockLLMProvider(
        responses=[
            {
                "sufficient_evidence": True,
                # Too many sentences + banned phrase → fail validator.
                "answer": (
                    "First. Second. Third. Fourth. You should invest now."
                ),
                "cited_chunk_id": "groww-hdfc-mid-cap#expense_ratio-01",
            },
            {
                "sufficient_evidence": True,
                "answer": "HDFC Mid Cap Fund Direct Growth has an expense ratio of 0.73%.",
                "cited_chunk_id": "groww-hdfc-mid-cap#expense_ratio-01",
            },
        ]
    )
    synth = _build_synthesizer(tmp_path, llm)
    response = synth.handle("What is the expense ratio of HDFC Mid Cap Fund?")
    assert response.response_type == ResponseType.FACTUAL
    assert len(llm.calls) == 2


def test_validator_retry_exhausted_falls_back(tmp_path: Path) -> None:
    bad = {
        "sufficient_evidence": True,
        "answer": "First. Second. Third. Fourth.",
        "cited_chunk_id": "groww-hdfc-mid-cap#expense_ratio-01",
    }
    llm = MockLLMProvider(responses=[bad, bad])
    synth = _build_synthesizer(tmp_path, llm)
    response = synth.handle("What is the expense ratio of HDFC Mid Cap Fund?")
    assert response.response_type == ResponseType.ABSTENTION
    assert len(llm.calls) == 2


def test_rate_limit_returns_safe_fallback(tmp_path: Path) -> None:
    llm = MockLLMProvider(responses=[LLMRateLimitError("429")])
    synth = _build_synthesizer(tmp_path, llm)
    response = synth.handle("What is the expense ratio of HDFC Mid Cap Fund?")
    assert response.response_type == ResponseType.ABSTENTION


def test_pii_and_advisory_bypass_llm(tmp_path: Path) -> None:
    llm = MockLLMProvider()
    synth = _build_synthesizer(tmp_path, llm)
    pii = synth.handle("My PAN is ABCDE1234F what is TER?")
    assert pii.response_type == ResponseType.REFUSAL_PII
    advisory = synth.handle("Should I invest in HDFC Mid Cap Fund?")
    assert advisory.response_type == ResponseType.REFUSAL_ADVISORY
    assert llm.calls == []


def test_performance_redirect_bypasses_llm(tmp_path: Path) -> None:
    llm = MockLLMProvider()
    synth = _build_synthesizer(tmp_path, llm)
    response = synth.handle("What is the 3 year return of HDFC Mid Cap Fund?")
    assert response.response_type == ResponseType.REDIRECT_PERFORMANCE
    assert llm.calls == []


def test_groq_adapter_json_and_429(tmp_path: Path) -> None:
    """Groq client parses JSON and maps HTTP 429 without calling embeddings."""
    from src.generation.llm import GroqLLMProvider

    class _FakeResponse:
        def __init__(self, status_code: int, payload: dict | None = None) -> None:
            self.status_code = status_code
            self._payload = payload or {}

        def json(self) -> dict:
            return self._payload

    class _FakeClient:
        def __init__(self) -> None:
            self.calls = 0
            self.next_status = 200
            self.payload = {
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"sufficient_evidence": true, "answer": "ok", '
                                '"cited_chunk_id": "x"}'
                            )
                        }
                    }
                ]
            }

        def post(self, url, headers=None, json=None):
            self.calls += 1
            assert "Authorization" in headers
            assert "api.groq.com" in url or url.endswith("/chat/completions")
            # Ensure embeddings are never mixed into this path.
            assert "embedding" not in url
            if self.next_status == 429:
                return _FakeResponse(429)
            return _FakeResponse(200, self.payload)

        def close(self) -> None:
            return None

    client = _FakeClient()
    provider = GroqLLMProvider(
        api_key="test-key",
        model="openai/gpt-oss-120b",
        client=client,  # type: ignore[arg-type]
        rpm_limit=100,
        rpd_limit=1000,
    )
    parsed = provider.complete_json(system="sys", user="usr")
    assert parsed["sufficient_evidence"] is True
    assert parsed["cited_chunk_id"] == "x"

    client.next_status = 429
    with pytest.raises(LLMRateLimitError):
        provider.complete_json(system="sys", user="usr")
