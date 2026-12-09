"""
vectorstore.py — Lightweight in-memory hybrid vector & keyword store.

Documents are embedded with deterministic feature hashing (no external model or
API required), so arbitrary text works instead of a fixed vocabulary. Swap
``_embed`` for a real embedding model later without touching callers.

This is a local, dependency-free store. The README's pgvector path is an
optional production backend; this module is the zero-config default.
"""

import hashlib
import math
import re
from typing import Any, Dict, List, Optional

from python_backend.rag.reranker import reciprocal_rank_fusion

_WORD_RE = re.compile(r"[a-z0-9]+")
_EMBED_DIM = 256


def _tokenize(text: str) -> List[str]:
    return _WORD_RE.findall((text or "").lower())


def _embed(text: str) -> List[float]:
    """Deterministic hashed bag-of-words embedding, L2-normalized."""
    vec = [0.0] * _EMBED_DIM
    for token in _tokenize(text):
        digest = int(hashlib.sha256(token.encode("utf-8")).hexdigest(), 16)
        idx = digest % _EMBED_DIM
        sign = 1.0 if (digest >> 8) & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


class SimpleVectorStore:
    """
    Lightweight document store supporting hybrid keyword search, cosine vector
    search, and Reciprocal Rank Fusion (RRF).
    """

    def __init__(self) -> None:
        self.documents: List[Dict[str, Any]] = []

    def add_document(self, doc_id: str, content: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Adds (or replaces) a document chunk in the vector store."""
        self.documents = [doc for doc in self.documents if doc["id"] != doc_id]
        self.documents.append(
            {
                "id": doc_id,
                "text": content or "",
                "metadata": metadata or {},
                "vector": _embed(content or ""),
            }
        )

    def add_texts(self, texts: List[str], metadatas: Optional[List[Dict[str, Any]]] = None) -> None:
        """Convenience batch insert; document ids are positional."""
        for i, text in enumerate(texts):
            metadata = metadatas[i] if metadatas and i < len(metadatas) else None
            self.add_document(f"doc-{i}", text, metadata)

    def __len__(self) -> int:
        return len(self.documents)

    def clear(self) -> None:
        self.documents.clear()

    def vector_search(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """Cosine similarity vector search over positive-similarity documents."""
        q_vec = _embed(query)
        scored = []
        for doc in self.documents:
            dot = sum(a * b for a, b in zip(q_vec, doc["vector"]))
            if dot > 0:
                scored.append((dot, doc))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [doc for _score, doc in scored[:top_k]]

    def keyword_search(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """Exact term-overlap keyword search."""
        q_terms = set(_tokenize(query))
        scored = []
        for doc in self.documents:
            d_terms = set(_tokenize(doc["text"]))
            overlap = len(q_terms.intersection(d_terms))
            if overlap > 0:
                scored.append((overlap, doc))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [doc for _score, doc in scored[:top_k]]

    def hybrid_search(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """Vector + keyword search merged with Reciprocal Rank Fusion (RRF)."""
        v_res = self.vector_search(query, top_k=top_k)
        k_res = self.keyword_search(query, top_k=top_k)
        return reciprocal_rank_fusion(v_res, k_res)[:top_k]
