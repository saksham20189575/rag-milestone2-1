"""Unit tests for BGE/mock embedding helpers."""

from __future__ import annotations

import math

import pytest

from src.config import BGE_QUERY_INSTRUCTION, Settings
from src.generation.llm import (
    EmbeddingError,
    MockEmbeddingProvider,
    get_embedding_provider,
    l2_normalize,
    resolve_embedding_dimension,
)


def test_l2_normalize_unit_length() -> None:
    vector = l2_normalize([3.0, 4.0])
    assert vector == pytest.approx([0.6, 0.8])
    assert math.isclose(math.sqrt(sum(x * x for x in vector)), 1.0)


def test_resolve_bge_dimensions() -> None:
    assert resolve_embedding_dimension("BAAI/bge-small-en-v1.5") == 384
    assert resolve_embedding_dimension("BAAI/bge-large-en-v1.5") == 1024
    assert resolve_embedding_dimension("unknown-model") is None


def test_mock_embedder_is_deterministic_and_normalized() -> None:
    embedder = MockEmbeddingProvider(dimension=16)
    docs = embedder.embed_documents(["Expense ratio\n0.73%"])
    again = embedder.embed_documents(["Expense ratio\n0.73%"])
    assert docs == again
    assert len(docs[0]) == 16
    assert math.isclose(math.sqrt(sum(x * x for x in docs[0])), 1.0, rel_tol=1e-5)

    queries = embedder.embed_queries(["What is the expense ratio?"])
    assert queries[0] != docs[0]


def test_get_embedding_provider_mock() -> None:
    settings = Settings(
        _env_file=None,
        embedding_provider="mock",
        embedding_model="mock-bge",
    )
    provider = get_embedding_provider(settings)
    assert isinstance(provider, MockEmbeddingProvider)
    assert provider.dimension == 32


def test_get_embedding_provider_rejects_cloud_in_phase1() -> None:
    settings = Settings(
        _env_file=None,
        embedding_provider="openai",
        embedding_model="text-embedding-3-small",
    )
    with pytest.raises(EmbeddingError, match="Unsupported embedding_provider"):
        get_embedding_provider(settings)


def test_bge_query_instruction_constant() -> None:
    assert "Represent this sentence for searching relevant passages:" in BGE_QUERY_INSTRUCTION
