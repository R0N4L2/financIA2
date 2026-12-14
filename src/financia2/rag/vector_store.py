from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

import numpy as np

from financia2.storage.duckdb_store import DuckDBStore


class DuckDBVectorStore:
    """Exact vector-search baseline over embeddings stored in DuckDB.

    HNSW/VSS can be added as an accelerator after measuring recall and restart behavior.
    The persisted FLOAT[] vectors remain the source of truth.
    """

    def __init__(self, store: DuckDBStore):
        self.store = store

    def add_document(self, text: str, embedding: list[float], *, source: str = "unknown",
                     source_uri: str | None = None, document_type: str = "research",
                     embedding_model: str = "unspecified", embedding_version: str = "1",
                     metadata: dict[str, Any] | None = None, chunk_size: int = 1200) -> str:
        if not text.strip():
            raise ValueError("Document text cannot be empty")
        vector = np.asarray(embedding, dtype=np.float32)
        if vector.ndim != 1 or vector.size == 0 or not np.isfinite(vector).all():
            raise ValueError("Embedding must be a finite, non-empty 1D vector")
        document_id = str(uuid.uuid4())
        chunk_id = str(uuid.uuid4())
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        # Chunking must happen before embedding so every chunk has its own vector.
        # This method stores exactly one already-chunked text unit.
        if len(text) > chunk_size:
            raise ValueError("Text exceeds chunk_size; split and embed each chunk before storing")
        with self.store.transaction() as conn:
            conn.execute(
                """INSERT INTO rag.documents(document_id, source, source_uri, document_type,
                   content_hash, metadata_json) VALUES (?, ?, ?, ?, ?, ?)""",
                [document_id, source, source_uri, document_type, digest, json.dumps(metadata or {})],
            )
            conn.execute(
                """INSERT INTO rag.chunks(chunk_id, document_id, chunk_index, text,
                   embedding_model, embedding_version, dimensions, embedding, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [chunk_id, document_id, 0, text, embedding_model, embedding_version,
                 int(vector.size), vector.tolist(), json.dumps(metadata or {})],
            )
        return document_id

    def add_chunk(self, document_id: str, text: str, embedding: list[float], *,
                  embedding_model: str, embedding_version: str = "1",
                  metadata: dict[str, Any] | None = None) -> str:
        vector = np.asarray(embedding, dtype=np.float32)
        if vector.ndim != 1 or vector.size == 0 or not np.isfinite(vector).all():
            raise ValueError("Embedding must be a finite, non-empty 1D vector")
        if not self.store.fetchone("SELECT document_id FROM rag.documents WHERE document_id=?", [document_id]):
            raise KeyError(f"Unknown document_id: {document_id}")
        chunk_id = str(uuid.uuid4())
        next_index = self.store.fetchone(
            "SELECT COALESCE(MAX(chunk_index), -1) + 1 FROM rag.chunks WHERE document_id=?",
            [document_id],
        )[0]
        self.store.execute(
            """INSERT INTO rag.chunks(chunk_id, document_id, chunk_index, text,
               embedding_model, embedding_version, dimensions, embedding, metadata_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [chunk_id, document_id, int(next_index), text, embedding_model, embedding_version,
             int(vector.size), vector.tolist(), json.dumps(metadata or {})],
        )
        return chunk_id

    def search(self, query_embedding: list[float], top_k: int = 8, *,
               embedding_model: str | None = None, document_type: str | None = None) -> list[dict]:
        query = np.asarray(query_embedding, dtype=np.float32)
        if query.ndim != 1 or query.size == 0 or not np.isfinite(query).all():
            raise ValueError("Query embedding must be a finite, non-empty vector")
        if top_k <= 0:
            raise ValueError("top_k must be positive")
        sql = """SELECT c.chunk_id, c.document_id, c.text, c.embedding, c.embedding_model,
                 d.source, d.source_uri, d.document_type, c.metadata_json
                 FROM rag.chunks c JOIN rag.documents d USING(document_id)
                 WHERE c.dimensions=?"""
        params: list[Any] = [int(query.size)]
        if embedding_model:
            sql += " AND c.embedding_model=?"
            params.append(embedding_model)
        if document_type:
            sql += " AND d.document_type=?"
            params.append(document_type)
        rows = self.store.fetchall(sql, params)
        scored = []
        qnorm = float(np.linalg.norm(query))
        for chunk_id, doc_id, text, raw_vector, model, source, uri, doc_type, metadata in rows:
            vector = np.asarray(raw_vector, dtype=np.float32)
            denom = qnorm * float(np.linalg.norm(vector))
            score = float(np.dot(query, vector) / denom) if denom else 0.0
            scored.append({"chunk_id": chunk_id, "document_id": doc_id, "text": text,
                           "score": score, "embedding_model": model, "source": source,
                           "source_uri": uri, "document_type": doc_type,
                           "metadata": json.loads(metadata) if metadata else {}})
        return sorted(scored, key=lambda item: item["score"], reverse=True)[:top_k]
