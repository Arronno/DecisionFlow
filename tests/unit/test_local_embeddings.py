"""Opt-in real MiniLM checks against a verified, already downloaded model cache."""

from pathlib import Path

import pytest

from decisionflow.knowledge.chunking import chunks
from decisionflow.knowledge.embedding_model import LocalEmbedder
from decisionflow.knowledge.extractor import extract_bytes

pytestmark = pytest.mark.embeddings


def test_real_model_shapes_determinism_and_full_chunk_inputs(request):
    backend = LocalEmbedder(Path(request.config.getoption("embedding_cache")))
    tokenizer = backend.prepare()
    source = extract_bytes(
        ("Document versioning preserves café 世界 evidence. " * 100).encode(),
        "text/plain",
        200,
        100000,
    )
    pieces = chunks(source, tokenizer)
    assert len(pieces) > 1
    assert all(source.text[c.start : c.end] == c.text for c in pieces)
    assert all(len(tokenizer.encode(c.text).ids) <= 222 for c in pieces)
    values = backend.embed([pieces[0].text, pieces[0].text])
    assert backend._model.model.model.get_providers() == ["CPUExecutionProvider"]
    assert len(values) == 2 and len(values[0]) == 384
    assert max(abs(a - b) for a, b in zip(values[0], values[1], strict=True)) < 1e-6
    assert abs(sum(x * x for x in values[0]) - 1) < 1e-6
