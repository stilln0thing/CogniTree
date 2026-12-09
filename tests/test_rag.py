"""Hybrid RAG vector store + knowledge base tool tests."""

from python_backend.rag.vectorstore import SimpleVectorStore


def test_hybrid_search_ranks_relevant_document():
    store = SimpleVectorStore()
    store.add_document("d1", "LangGraph orchestrates multi-node agent state graphs.")
    store.add_document("d2", "Bananas are a good source of potassium.")
    store.add_document("d3", "PostgreSQL pgvector stores vector embeddings.")

    results = store.hybrid_search("LangGraph agent state", top_k=2)
    assert results
    assert results[0]["id"] == "d1"
    assert "rrf_score" in results[0]


def test_add_document_replaces_same_id():
    store = SimpleVectorStore()
    store.add_document("d1", "old text")
    store.add_document("d1", "new text")
    assert len(store) == 1
    assert store.documents[0]["text"] == "new text"


def test_empty_query_returns_no_keyword_hits():
    store = SimpleVectorStore()
    store.add_document("d1", "some content")
    assert store.keyword_search("") == []


def test_knowledge_base_tool_indexes_files(tmp_path, monkeypatch):
    from python_backend.tools import knowledge_base

    kb = tmp_path / "knowledge"
    kb.mkdir()
    (kb / "a.md").write_text("CogniTree uses LangGraph and tree-native branching.")
    (kb / "b.txt").write_text("Ollama runs models locally for free.")

    monkeypatch.setenv("AGENT_KB_DIR", str(kb))
    knowledge_base._SIGNATURE = None
    knowledge_base._STORE.clear()

    out = knowledge_base.search_knowledge_base.invoke({"query": "LangGraph branching", "top_k": 2})
    assert "LangGraph" in out
    assert "source" in out.lower() or "score" in out.lower()
