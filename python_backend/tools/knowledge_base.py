"""
knowledge_base.py — Local hybrid RAG tool over a workspace knowledge folder.

Drop ``.md`` / ``.txt`` files into ``AGENT_KB_DIR`` (default
``<workspace>/knowledge``) and the agent can retrieve them with hybrid
vector + keyword search. No database or embedding API required.
"""

import os
import threading
from typing import List, Optional, Tuple

from langchain_core.tools import tool

from python_backend.config import workspace_dir
from python_backend.logger import setup_logger
from python_backend.rag.vectorstore import SimpleVectorStore
from python_backend.tools.security import sanitize_output

logger = setup_logger("cognitree.tools.knowledge_base")

_STORE = SimpleVectorStore()
_SIGNATURE: Optional[Tuple] = None
_LOCK = threading.Lock()
_MAX_FILE_BYTES = 200_000
_CHUNK_CHARS = 1200


def _kb_dir() -> str:
    return os.path.abspath(os.getenv("AGENT_KB_DIR", os.path.join(workspace_dir(), "knowledge")))


def _iter_files(base: str) -> List[str]:
    found: List[str] = []
    if not os.path.isdir(base):
        return found
    for root, _dirs, files in os.walk(base):
        for name in files:
            if name.lower().endswith((".md", ".txt")):
                found.append(os.path.join(root, name))
    return sorted(found)


def _chunk(text: str, size: int = _CHUNK_CHARS) -> List[str]:
    if len(text) <= size:
        return [text]
    chunks = []
    for start in range(0, len(text), size):
        chunks.append(text[start : start + size])
    return chunks


def index_knowledge_base(force: bool = False) -> int:
    """(Re)index the knowledge folder if files changed. Returns chunk count."""
    global _SIGNATURE
    with _LOCK:
        base = _kb_dir()
        files = _iter_files(base)
        signature = tuple((path, os.path.getmtime(path)) for path in files)
        if not force and signature == _SIGNATURE:
            return len(_STORE)

        _STORE.clear()
        for path in files:
            try:
                if os.path.getsize(path) > _MAX_FILE_BYTES:
                    logger.warning("Skipping oversized knowledge file: %s", path)
                    continue
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    content = fh.read()
            except Exception as exc:
                logger.warning("Could not read knowledge file %s: %s", path, exc)
                continue

            rel = os.path.relpath(path, base)
            for i, chunk in enumerate(_chunk(content)):
                _STORE.add_document(f"{rel}#{i}", chunk, {"source": rel, "chunk": i})

        _SIGNATURE = signature
        logger.info("Indexed %d knowledge chunk(s) from %s", len(_STORE), base)
        return len(_STORE)


@tool
def search_knowledge_base(query: str, top_k: int = 4) -> str:
    """Searches the local knowledge base (workspace/knowledge) using hybrid RAG."""
    try:
        index_knowledge_base()
        if len(_STORE) == 0:
            return (
                "Knowledge base is empty. Add .md or .txt files to "
                f"'{_kb_dir()}' and try again."
            )
        results = _STORE.hybrid_search(query, top_k=top_k)
        if not results:
            return f"No knowledge base results found for '{query}'."
        lines = []
        for i, doc in enumerate(results, 1):
            source = doc.get("metadata", {}).get("source", doc.get("id", "unknown"))
            lines.append(f"[{i}] {source} (score={doc.get('rrf_score')})\n{doc.get('text', '')}\n")
        return sanitize_output("\n".join(lines))
    except Exception as exc:
        return f"Error searching knowledge base: {exc}"
