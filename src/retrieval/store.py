"""SQLite metadata + ChromaDB dense vectors + BM25 lexical index.

Designed for hard ``scheme_id`` / ``topics`` metadata filters before dense/BM25
fusion in the Phase 3 retriever. Ingestion rebuilds indexes into a staging
directory and swaps them into place so partial failures never corrupt live data.
"""

from __future__ import annotations

import gc
import json
import logging
import pickle
import re
import shutil
import sqlite3
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rank_bm25 import BM25Okapi

from src.config import Settings, get_settings
from src.generation.llm import EmbeddingProvider
from src.schemas import ChunkRecord, DocType, DocumentRecord, SourceAuthority

__all__ = [
    "BM25Index",
    "IndexStore",
    "IndexStoreError",
    "tokenize_for_bm25",
]

logger = logging.getLogger(__name__)

_COLLECTION_NAME = "mf_faq_chunks"
_META_EMBEDDING_MODEL = "embedding_model"
_META_EMBEDDING_DIM = "embedding_dimension"
# Keep percentages glued to numbers (e.g. ``0.73%``) for exact BM25 hits.
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?%?", re.IGNORECASE)


class IndexStoreError(RuntimeError):
    """Raised when the local index cannot be read or written safely."""


def tokenize_for_bm25(text: str) -> list[str]:
    """Lowercase alphanumerics + percentages for lexical matching (e.g. ``0.73%``)."""
    return [m.group(0).lower() for m in _TOKEN_RE.finditer(text)]


def _pack_embedding(vector: Sequence[float]) -> bytes:
    return struct.pack(f"{len(vector)}f", *[float(x) for x in vector])


def _unpack_embedding(blob: bytes) -> list[float]:
    n = len(blob) // 4
    return list(struct.unpack(f"{n}f", blob))


@dataclass
class BM25Index:
    """Persisted BM25 corpus aligned 1:1 with ``chunk_ids``."""

    chunk_ids: list[str]
    tokenized_corpus: list[list[str]]
    scheme_ids: list[str | None]
    topics: list[list[str]]
    embedding_model: str

    def build(self) -> BM25Okapi:
        if not self.tokenized_corpus:
            # rank_bm25 rejects an empty corpus; callers must guard empty search.
            raise IndexStoreError("Cannot build BM25 over an empty corpus.")
        return BM25Okapi(self.tokenized_corpus)


class IndexStore:
    """Local hybrid index: SQLite provenance, Chroma vectors, BM25 pickle."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        index_dir: Path | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        staging: bool = False,
    ) -> None:
        self.settings = settings or get_settings()
        root = Path(index_dir) if index_dir is not None else Path(self.settings.index_dir)
        self.index_dir = root / "staging" if staging else root
        self.embedding_provider = embedding_provider
        self.index_dir.mkdir(parents=True, exist_ok=True)
        # FastAPI runs sync routes in a worker thread; allow the shared connection.
        self._conn = sqlite3.connect(self.sqlite_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._ensure_schema()
        self._chroma_client: Any | None = None
        self._collection: Any | None = None

    # ------------------------------------------------------------------ paths

    @property
    def sqlite_path(self) -> Path:
        return self.index_dir / "metadata.db"

    @property
    def chroma_dir(self) -> Path:
        return self.index_dir / "chroma"

    @property
    def bm25_path(self) -> Path:
        return self.index_dir / "bm25.pkl"

    # ------------------------------------------------------------------ schema

    def _ensure_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                source_id TEXT PRIMARY KEY,
                scheme_id TEXT,
                authority TEXT NOT NULL,
                doc_type TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE,
                content_hash TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                last_checked_at TEXT NOT NULL,
                document_date TEXT,
                text_hash TEXT
            );

            CREATE TABLE IF NOT EXISTS chunks (
                chunk_id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL REFERENCES documents(source_id) ON DELETE CASCADE,
                scheme_id TEXT,
                section_title TEXT,
                topics_json TEXT NOT NULL,
                content TEXT NOT NULL,
                token_count INTEGER NOT NULL,
                authority TEXT,
                source_url TEXT,
                fetched_at TEXT
            );

            CREATE TABLE IF NOT EXISTS chunk_embeddings (
                chunk_id TEXT PRIMARY KEY REFERENCES chunks(chunk_id) ON DELETE CASCADE,
                embedding BLOB NOT NULL,
                embedding_model TEXT NOT NULL,
                content_hash TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS index_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_scheme ON chunks(scheme_id);
            CREATE INDEX IF NOT EXISTS idx_chunks_source ON chunks(source_id);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        self._release_chroma()

    def _release_chroma(self) -> None:
        """Drop Chroma handles and clear the process-wide client cache.

        PersistentClient keeps SQLite locks alive via a shared system cache; if we
        ``rmtree`` the chroma directory without clearing that cache, the next open
        fails with ``attempt to write a readonly database``.
        """
        self._collection = None
        self._chroma_client = None
        try:
            from chromadb.api.client import SharedSystemClient

            SharedSystemClient.clear_system_cache()
        except Exception:  # pragma: no cover - best-effort cleanup
            pass
        gc.collect()

    def __enter__(self) -> IndexStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ meta

    def get_meta(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM index_meta WHERE key = ?", (key,)
        ).fetchone()
        return None if row is None else str(row["value"])

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO index_meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    def embedding_model_matches(self, model_name: str | None = None) -> bool:
        expected = model_name or (
            self.embedding_provider.model_name if self.embedding_provider else None
        )
        if expected is None:
            return False
        stored = self.get_meta(_META_EMBEDDING_MODEL)
        return stored == expected

    def require_embedding_provider(self) -> EmbeddingProvider:
        if self.embedding_provider is None:
            raise IndexStoreError("IndexStore requires an EmbeddingProvider for this operation.")
        return self.embedding_provider

    # ------------------------------------------------------------------ documents

    def get_document(self, source_id: str) -> DocumentRecord | None:
        row = self._conn.execute(
            "SELECT * FROM documents WHERE source_id = ?", (source_id,)
        ).fetchone()
        if row is None:
            return None
        return DocumentRecord(
            source_id=row["source_id"],
            scheme_id=row["scheme_id"],
            authority=SourceAuthority(row["authority"]),
            doc_type=DocType(row["doc_type"]),
            url=row["url"],
            content_hash=row["content_hash"],
            fetched_at=row["fetched_at"],
            last_checked_at=row["last_checked_at"],
            document_date=row["document_date"],
        )

    def get_document_content_hash(self, source_id: str) -> str | None:
        row = self._conn.execute(
            "SELECT content_hash FROM documents WHERE source_id = ?", (source_id,)
        ).fetchone()
        return None if row is None else str(row["content_hash"])

    def upsert_document(
        self,
        document: DocumentRecord,
        *,
        text_hash: str | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO documents(
                source_id, scheme_id, authority, doc_type, url, content_hash,
                fetched_at, last_checked_at, document_date, text_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                scheme_id = excluded.scheme_id,
                authority = excluded.authority,
                doc_type = excluded.doc_type,
                url = excluded.url,
                content_hash = excluded.content_hash,
                fetched_at = excluded.fetched_at,
                last_checked_at = excluded.last_checked_at,
                document_date = excluded.document_date,
                text_hash = COALESCE(excluded.text_hash, documents.text_hash)
            """,
            (
                document.source_id,
                document.scheme_id,
                document.authority.value,
                document.doc_type.value,
                document.url,
                document.content_hash,
                document.fetched_at,
                document.last_checked_at,
                document.document_date,
                text_hash,
            ),
        )
        self._conn.commit()

    def touch_last_checked(self, source_id: str, checked_at: str) -> None:
        self._conn.execute(
            "UPDATE documents SET last_checked_at = ? WHERE source_id = ?",
            (checked_at, source_id),
        )
        self._conn.commit()

    def document_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM documents").fetchone()
        return int(row["n"])

    def list_source_ids(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT source_id FROM documents ORDER BY source_id"
        ).fetchall()
        return [str(r["source_id"]) for r in rows]

    # ------------------------------------------------------------------ chunks

    def replace_source_chunks(self, source_id: str, chunks: Sequence[ChunkRecord]) -> None:
        """Replace all chunks for *source_id* (embeddings for those IDs are cleared)."""
        self._conn.execute("DELETE FROM chunks WHERE source_id = ?", (source_id,))
        for chunk in chunks:
            if chunk.source_id != source_id:
                raise IndexStoreError(
                    f"Chunk {chunk.chunk_id!r} source_id {chunk.source_id!r} "
                    f"does not match {source_id!r}."
                )
            self._conn.execute(
                """
                INSERT INTO chunks(
                    chunk_id, source_id, scheme_id, section_title, topics_json,
                    content, token_count, authority, source_url, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk.chunk_id,
                    chunk.source_id,
                    chunk.scheme_id,
                    chunk.section_title,
                    json.dumps(list(chunk.topics)),
                    chunk.content,
                    chunk.token_count,
                    chunk.authority.value if chunk.authority else None,
                    chunk.source_url,
                    chunk.fetched_at,
                ),
            )
        self._conn.commit()

    def list_chunks(
        self,
        *,
        scheme_id: str | None = None,
        source_id: str | None = None,
        topics: Sequence[str] | None = None,
        general_only: bool = False,
    ) -> list[ChunkRecord]:
        """Load chunks with optional hard metadata filters (scheme / topics)."""
        clauses: list[str] = []
        params: list[Any] = []
        if source_id is not None:
            clauses.append("source_id = ?")
            params.append(source_id)
        if general_only:
            clauses.append("scheme_id IS NULL")
        elif scheme_id is not None:
            clauses.append("scheme_id = ?")
            params.append(scheme_id)
        sql = "SELECT * FROM chunks"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY chunk_id"
        rows = self._conn.execute(sql, params).fetchall()
        records = [self._row_to_chunk(row) for row in rows]
        if topics:
            wanted = set(topics)
            records = [c for c in records if wanted.intersection(c.topics)]
        return records

    def get_chunk(self, chunk_id: str) -> ChunkRecord | None:
        row = self._conn.execute(
            "SELECT * FROM chunks WHERE chunk_id = ?", (chunk_id,)
        ).fetchone()
        return None if row is None else self._row_to_chunk(row)

    def chunk_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()
        return int(row["n"])

    def corpus_last_updated(self) -> str | None:
        row = self._conn.execute(
            "SELECT MAX(fetched_at) AS d FROM documents"
        ).fetchone()
        value = row["d"] if row else None
        return str(value) if value else None

    @staticmethod
    def _row_to_chunk(row: sqlite3.Row) -> ChunkRecord:
        topics = json.loads(row["topics_json"] or "[]")
        return ChunkRecord(
            chunk_id=row["chunk_id"],
            source_id=row["source_id"],
            scheme_id=row["scheme_id"],
            section_title=row["section_title"],
            topics=list(topics),
            content=row["content"],
            token_count=int(row["token_count"]),
            authority=SourceAuthority(row["authority"]) if row["authority"] else None,
            source_url=row["source_url"],
            fetched_at=row["fetched_at"],
        )

    # ------------------------------------------------------------------ embeddings

    def get_stored_embedding(self, chunk_id: str) -> list[float] | None:
        row = self._conn.execute(
            "SELECT embedding, embedding_model FROM chunk_embeddings WHERE chunk_id = ?",
            (chunk_id,),
        ).fetchone()
        if row is None:
            return None
        if self.embedding_provider and row["embedding_model"] != self.embedding_provider.model_name:
            return None
        return _unpack_embedding(row["embedding"])

    def embedding_reusable(
        self,
        chunk_id: str,
        *,
        content_hash: str,
        model_name: str,
    ) -> list[float] | None:
        """Return a stored vector when model + document hash still match."""
        row = self._conn.execute(
            """
            SELECT embedding FROM chunk_embeddings
            WHERE chunk_id = ? AND embedding_model = ? AND content_hash = ?
            """,
            (chunk_id, model_name, content_hash),
        ).fetchone()
        if row is None:
            return None
        return _unpack_embedding(row["embedding"])

    def upsert_embeddings(
        self,
        *,
        chunk_ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        content_hash: str,
        model_name: str,
    ) -> None:
        if len(chunk_ids) != len(embeddings):
            raise IndexStoreError("chunk_ids and embeddings length mismatch.")
        for chunk_id, vector in zip(chunk_ids, embeddings, strict=True):
            self._conn.execute(
                """
                INSERT INTO chunk_embeddings(chunk_id, embedding, embedding_model, content_hash)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chunk_id) DO UPDATE SET
                    embedding = excluded.embedding,
                    embedding_model = excluded.embedding_model,
                    content_hash = excluded.content_hash
                """,
                (chunk_id, _pack_embedding(vector), model_name, content_hash),
            )
        self._conn.commit()

    def clear_all(self) -> None:
        """Wipe SQLite tables and on-disk Chroma/BM25 artifacts in this index dir."""
        self._conn.executescript(
            """
            DELETE FROM chunk_embeddings;
            DELETE FROM chunks;
            DELETE FROM documents;
            DELETE FROM index_meta;
            """
        )
        self._conn.commit()
        self._release_chroma()
        if self.chroma_dir.exists():
            shutil.rmtree(self.chroma_dir)
        if self.bm25_path.exists():
            self.bm25_path.unlink()

    # ------------------------------------------------------------------ index build

    def embed_and_index_all(
        self,
        *,
        force_reembed: bool = False,
    ) -> dict[str, int]:
        """Embed every SQLite chunk (skipping reusable vectors) and rebuild Chroma+BM25."""
        provider = self.require_embedding_provider()
        if not self.embedding_model_matches(provider.model_name):
            # Model switch: drop dense cache so dimensions never mix.
            self._conn.execute("DELETE FROM chunk_embeddings")
            self._conn.commit()
            force_reembed = True

        chunks = self.list_chunks()
        if not chunks:
            raise IndexStoreError("No chunks available to index.")

        # Map source_id -> content_hash for reuse checks.
        hash_by_source = {
            sid: self.get_document_content_hash(sid) or ""
            for sid in {c.source_id for c in chunks}
        }

        vectors: list[list[float]] = []
        to_embed_ids: list[str] = []
        to_embed_texts: list[str] = []
        reused = 0

        pending_index: list[int] = []
        for index, chunk in enumerate(chunks):
            content_hash = hash_by_source.get(chunk.source_id, "")
            existing = None
            if not force_reembed and content_hash:
                existing = self.embedding_reusable(
                    chunk.chunk_id,
                    content_hash=content_hash,
                    model_name=provider.model_name,
                )
            if existing is not None:
                vectors.append(existing)
                reused += 1
            else:
                vectors.append([])  # placeholder
                pending_index.append(index)
                to_embed_ids.append(chunk.chunk_id)
                to_embed_texts.append(chunk.content)

        newly_embedded = 0
        if to_embed_texts:
            fresh = provider.embed_documents(to_embed_texts)
            if len(fresh) != len(to_embed_texts):
                raise IndexStoreError("Embedding provider returned unexpected batch size.")
            if fresh and len(fresh[0]) != provider.dimension:
                raise IndexStoreError(
                    f"Embedding dimension {len(fresh[0])} != provider.dimension "
                    f"{provider.dimension}."
                )
            # Group upserts by source content_hash.
            by_hash: dict[str, tuple[list[str], list[list[float]]]] = {}
            for chunk_id, vector in zip(to_embed_ids, fresh, strict=True):
                chunk = next(c for c in chunks if c.chunk_id == chunk_id)
                content_hash = hash_by_source.get(chunk.source_id, "")
                ids, vecs = by_hash.setdefault(content_hash, ([], []))
                ids.append(chunk_id)
                vecs.append(vector)
            for content_hash, (ids, vecs) in by_hash.items():
                self.upsert_embeddings(
                    chunk_ids=ids,
                    embeddings=vecs,
                    content_hash=content_hash,
                    model_name=provider.model_name,
                )
            for slot, vector in zip(pending_index, fresh, strict=True):
                vectors[slot] = vector
            newly_embedded = len(fresh)

        self._rebuild_chroma(chunks, vectors, model_name=provider.model_name)
        self._rebuild_bm25(chunks, model_name=provider.model_name)
        self.set_meta(_META_EMBEDDING_MODEL, provider.model_name)
        self.set_meta(_META_EMBEDDING_DIM, str(provider.dimension))

        return {
            "documents": self.document_count(),
            "chunks": len(chunks),
            "embedded_new": newly_embedded,
            "embedded_reused": reused,
        }

    def _rebuild_chroma(
        self,
        chunks: Sequence[ChunkRecord],
        embeddings: Sequence[Sequence[float]],
        *,
        model_name: str,
    ) -> None:
        if len(chunks) != len(embeddings):
            raise IndexStoreError("chunks/embeddings length mismatch for Chroma rebuild.")
        # Fresh directory avoids mixed-dimension leftovers.
        self._release_chroma()
        if self.chroma_dir.exists():
            shutil.rmtree(self.chroma_dir)
        self.chroma_dir.mkdir(parents=True, exist_ok=True)

        collection = self._get_collection(create=True)
        ids = [c.chunk_id for c in chunks]
        documents = [c.content for c in chunks]
        metadatas = [self._chunk_metadata(c, model_name=model_name) for c in chunks]
        vectors = [[float(x) for x in row] for row in embeddings]
        # Chroma batch upsert.
        collection.add(
            ids=ids,
            documents=documents,
            metadatas=metadatas,
            embeddings=vectors,
        )
        logger.info("Wrote %s vectors to Chroma at %s", len(ids), self.chroma_dir)

    def _rebuild_bm25(self, chunks: Sequence[ChunkRecord], *, model_name: str) -> None:
        index = BM25Index(
            chunk_ids=[c.chunk_id for c in chunks],
            tokenized_corpus=[tokenize_for_bm25(c.content) for c in chunks],
            scheme_ids=[c.scheme_id for c in chunks],
            topics=[list(c.topics) for c in chunks],
            embedding_model=model_name,
        )
        # Validate BM25 builds for non-empty corpora.
        _ = index.build()
        self.bm25_path.write_bytes(pickle.dumps(index, protocol=pickle.HIGHEST_PROTOCOL))
        logger.info("Wrote BM25 index (%s chunks) to %s", len(chunks), self.bm25_path)

    @staticmethod
    def _chunk_metadata(chunk: ChunkRecord, *, model_name: str) -> dict[str, Any]:
        # Chroma metadata values must be str/int/float/bool — no None.
        return {
            "chunk_id": chunk.chunk_id,
            "source_id": chunk.source_id,
            "scheme_id": chunk.scheme_id or "",
            "topics": json.dumps(list(chunk.topics)),
            "source_url": chunk.source_url or "",
            "fetched_at": chunk.fetched_at or "",
            "section_title": chunk.section_title or "",
            "authority": chunk.authority.value if chunk.authority else "",
            "embedding_model": model_name,
        }

    def _get_collection(self, *, create: bool = False) -> Any:
        if self._collection is not None:
            return self._collection
        try:
            import chromadb
            from chromadb.config import Settings as ChromaSettings
        except ImportError as exc:  # pragma: no cover
            raise IndexStoreError("chromadb is required for the vector index.") from exc

        self._chroma_client = chromadb.PersistentClient(
            path=str(self.chroma_dir),
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        if create:
            self._collection = self._chroma_client.get_or_create_collection(
                name=_COLLECTION_NAME,
                metadata={"hnsw:space": "cosine"},
            )
        else:
            try:
                self._collection = self._chroma_client.get_collection(_COLLECTION_NAME)
            except Exception as exc:
                raise IndexStoreError(
                    f"Chroma collection {_COLLECTION_NAME!r} is missing at {self.chroma_dir}."
                ) from exc
        return self._collection

    # ------------------------------------------------------------------ search helpers (Phase 3)

    def load_bm25(self) -> BM25Index:
        if not self.bm25_path.is_file():
            raise IndexStoreError(f"BM25 index missing: {self.bm25_path}")
        payload = pickle.loads(self.bm25_path.read_bytes())
        if not isinstance(payload, BM25Index):
            raise IndexStoreError("Corrupt BM25 pickle (unexpected type).")
        return payload

    def chroma_count(self) -> int:
        if not self.chroma_dir.exists():
            return 0
        try:
            return int(self._get_collection(create=False).count())
        except IndexStoreError:
            return 0

    def counts_match(self) -> bool:
        """SQLite chunk count must equal Chroma and BM25 sizes."""
        n = self.chunk_count()
        if n == 0:
            return False
        try:
            bm25 = self.load_bm25()
        except IndexStoreError:
            return False
        return n == self.chroma_count() == len(bm25.chunk_ids)

    def query_dense(
        self,
        query_embedding: Sequence[float],
        *,
        n_results: int = 10,
        scheme_id: str | None = None,
        topics: Sequence[str] | None = None,
        general_only: bool = False,
    ) -> list[tuple[str, float]]:
        """Return ``(chunk_id, distance)`` pairs from Chroma (lower distance = closer)."""
        collection = self._get_collection(create=False)
        where = self._chroma_where(
            scheme_id=scheme_id, topics=topics, general_only=general_only
        )
        kwargs: dict[str, Any] = {
            "query_embeddings": [[float(x) for x in query_embedding]],
            "n_results": n_results,
            "include": ["distances"],
        }
        if where is not None:
            kwargs["where"] = where
        result = collection.query(**kwargs)
        ids = (result.get("ids") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        return list(zip(ids, distances, strict=True))

    def query_bm25(
        self,
        query: str,
        *,
        n_results: int = 10,
        scheme_id: str | None = None,
        topics: Sequence[str] | None = None,
        general_only: bool = False,
    ) -> list[tuple[str, float]]:
        """Return ``(chunk_id, score)`` pairs (higher is better)."""
        index = self.load_bm25()
        if not index.chunk_ids:
            return []
        bm25 = index.build()
        scores = bm25.get_scores(tokenize_for_bm25(query))
        ranked: list[tuple[str, float]] = []
        topic_filter = set(topics) if topics else None
        for i, score in enumerate(scores):
            sid = index.scheme_ids[i]
            if general_only and sid is not None:
                continue
            if scheme_id is not None and sid != scheme_id:
                continue
            if topic_filter is not None and not topic_filter.intersection(index.topics[i]):
                continue
            ranked.append((index.chunk_ids[i], float(score)))
        ranked.sort(key=lambda item: item[1], reverse=True)
        return ranked[:n_results]

    @staticmethod
    def _chroma_where(
        *,
        scheme_id: str | None,
        topics: Sequence[str] | None,
        general_only: bool,
    ) -> dict[str, Any] | None:
        clauses: list[dict[str, Any]] = []
        if general_only:
            clauses.append({"scheme_id": ""})
        elif scheme_id is not None:
            clauses.append({"scheme_id": scheme_id})
        # Topics are stored as a JSON string; exact-match filter is applied in Python
        # by the retriever when needed. Keep Chroma filter on scheme only here.
        _ = topics  # reserved for Phase 3 retriever post-filter
        if not clauses:
            return None
        if len(clauses) == 1:
            return clauses[0]
        return {"$and": clauses}


def promote_staging_index(*, live_dir: Path, staging_dir: Path) -> None:
    """Replace *live_dir* with a successful staging build (backup-then-swap)."""
    live_dir = Path(live_dir)
    staging_dir = Path(staging_dir)
    if not staging_dir.is_dir():
        raise IndexStoreError(f"Staging index missing: {staging_dir}")

    backup = live_dir.parent / f"{live_dir.name}.bak"
    if backup.exists():
        shutil.rmtree(backup)

    if live_dir.exists():
        live_dir.rename(backup)
    staging_dir.rename(live_dir)
    if backup.exists():
        shutil.rmtree(backup)
    logger.info("Promoted staging index to %s", live_dir)
