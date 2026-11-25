"""Deterministic adjacent-chunk suppression and explicit provenance fields."""

from uuid import uuid4

from decisionflow.knowledge.retrieval import RetrievalHit, deduplicate


def hit(**changes):
    return RetrievalHit(
        document_id=uuid4(),
        snapshot_id=uuid4(),
        index_id=uuid4(),
        chunk_id=uuid4(),
        filename="notes.md",
        version=1,
        position=0,
        text="Evidence",
        start=0,
        end=8,
        page=None,
        heading=None,
        score=0.9,
    ).model_copy(update=changes)


def test_dedup_prefers_ranked_hit_and_suppresses_neighbors_and_overlap():
    best = hit(position=1, start=100, end=200, text="Best hit")
    adjacent = best.model_copy(
        update={
            "chunk_id": uuid4(),
            "position": 0,
            "score": 0.8,
            "start": 0,
            "end": 110,
            "text": "Adjacent",
        }
    )
    separate = best.model_copy(
        update={
            "chunk_id": uuid4(),
            "position": 4,
            "score": 0.7,
            "start": 500,
            "end": 600,
            "text": "Separate",
        }
    )
    assert deduplicate([best, adjacent, separate], 6) == [best, separate]


def test_different_pages_and_distinct_documents_keep_citations():
    first = hit(page=1)
    second = first.model_copy(
        update={
            "chunk_id": uuid4(),
            "page": 2,
            "position": 1,
            "text": "Second page",
            "start": 100,
            "end": 111,
        }
    )
    other = hit()
    assert deduplicate([first, second, other], 2) == [first, second]


def test_repeated_text_within_document_is_not_returned_twice():
    first = hit()
    repeated = first.model_copy(
        update={"chunk_id": uuid4(), "position": 4, "start": 500, "end": 508}
    )
    assert deduplicate([first, repeated], 6) == [first]
