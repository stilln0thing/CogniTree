"""Unit tests for Reciprocal Rank Fusion (rag/reranker.py).

The fusion math is a headline feature, so it gets direct coverage of the
formula, ordering guarantees, and degenerate inputs.
"""

from python_backend.rag.reranker import reciprocal_rank_fusion


def _doc(doc_id):
    return {"id": doc_id, "text": f"text of {doc_id}"}


def test_doc_ranked_first_in_both_lists_gets_sum_of_both_ranks():
    fused = reciprocal_rank_fusion([_doc("a")], [_doc("a")], k=60)
    # rank 1 in vector (1/61) + rank 1 in keyword (1/61)
    assert fused[0]["rrf_score"] == round(2 * (1 / 61), 5)


def test_doc_present_in_both_lists_outranks_doc_in_one():
    fused = reciprocal_rank_fusion(
        [_doc("both"), _doc("one")],
        [_doc("both"), _doc("other")],
    )
    ids = [d["id"] for d in fused]
    assert ids[0] == "both"
    assert set(ids[1:]) == {"one", "other"}


def test_disjoint_lists_are_merged_in_score_order():
    vector = [_doc("v1"), _doc("v2"), _doc("v3")]
    keyword = [_doc("k1"), _doc("k2")]
    fused = reciprocal_rank_fusion(vector, keyword)

    assert {d["id"] for d in fused} == {"v1", "v2", "v3", "k1", "k2"}
    # v1 and k1 are both rank 1 in their lists: tie at the top.
    assert fused[0]["rrf_score"] == fused[1]["rrf_score"] == round(1 / 61, 5)
    # Scores are monotonically non-increasing over the fused list.
    scores = [d["rrf_score"] for d in fused]
    assert scores == sorted(scores, reverse=True)


def test_rank_2_scores_below_rank_1():
    fused = reciprocal_rank_fusion([_doc("first"), _doc("second")], [])
    assert fused[0]["rrf_score"] == round(1 / 61, 5)
    assert fused[1]["rrf_score"] == round(1 / 62, 5)


def test_empty_inputs_return_empty():
    assert reciprocal_rank_fusion([], []) == []


def test_vector_only_without_keyword_list():
    fused = reciprocal_rank_fusion([_doc("a"), _doc("b")], [])
    assert [d["id"] for d in fused] == ["a", "b"]


def test_docs_without_id_fall_back_to_text_key():
    docs = [{"text": "unique text A"}, {"text": "unique text B"}]
    fused = reciprocal_rank_fusion(docs, [])
    assert len(fused) == 2
    assert {d["text"] for d in fused} == {"unique text A", "unique text B"}


def test_fused_entries_keep_original_document_fields():
    doc = {"id": "a", "text": "hello", "metadata": {"source": "notes.md"}}
    fused = reciprocal_rank_fusion([doc], [])
    assert fused[0]["metadata"] == {"source": "notes.md"}
    assert fused[0]["text"] == "hello"
    # The fused entry is a copy: adding rrf_score must not mutate the input doc.
    assert "rrf_score" not in doc


def test_smaller_k_sharpens_top_rank_advantage():
    fused = reciprocal_rank_fusion([_doc("top"), _doc("second")], [], k=1)
    # k=1: rank 1 -> 1/2, rank 2 -> 1/3
    assert fused[0]["rrf_score"] == round(1 / 2, 5)
    assert fused[1]["rrf_score"] == round(1 / 3, 5)
