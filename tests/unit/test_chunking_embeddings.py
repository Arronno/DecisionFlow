"""Token windows and model-cache policy without downloading or loading weights."""

import math

import pytest
from tokenizers import Tokenizer, models, pre_tokenizers, processors

from decisionflow.knowledge.chunking import chunks
from decisionflow.knowledge.embedding_model import (
    DIMENSIONS,
    FILES,
    REVISION,
    model_path,
    normalized_vector,
    verify_cache,
)
from decisionflow.knowledge.errors import DocumentError
from decisionflow.knowledge.extractor import extract_bytes


def tokenizer():
    value = Tokenizer(
        models.WordPiece(
            {"[UNK]": 0, "word": 1, "café": 2, "[CLS]": 3, "[SEP]": 4}, unk_token="[UNK]"
        )
    )
    value.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
    value.post_processor = processors.TemplateProcessing(
        single="[CLS] $A [SEP]", special_tokens=[("[CLS]", 3), ("[SEP]", 4)]
    )
    return value


def test_token_windows_overlap_and_exact_offsets():
    source = extract_bytes(("word " * 500).encode(), "text/plain", 200, 10000)
    result = chunks(source, tokenizer())
    assert len(result) == 3
    assert [c.tokens for c in result] == [200, 200, 160]
    assert result[1].start == 170 * 5
    assert all(source.text[c.start : c.end] == c.text for c in result)
    assert result[-1].end == len(source.text)


def test_page_heading_and_unicode_boundaries():
    source = extract_bytes(
        "# Heading\ncafé 你好\n## Next\nword".encode(), "text/markdown", 200, 1000
    )
    result = chunks(source, tokenizer())
    assert [c.heading for c in result] == ["Heading", "Next"]
    assert all(source.text[c.start : c.end] == c.text for c in result)
    assert "café 你好" in result[0].text


@pytest.mark.parametrize(
    "data,maximum,error",
    [("word " * 500, 1, "index_chunk_limit"), ("a" * 12001, 10, "chunk_text_too_large")],
)
def test_chunk_limits_fail_without_silent_truncation(data, maximum, error):
    source = extract_bytes(data.encode(), "text/plain", 200, 1000000)
    with pytest.raises(DocumentError, match=error):
        chunks(source, tokenizer(), maximum=maximum)


@pytest.mark.parametrize(
    "values", [[0.0] * 384, [float("nan")] * 384, [float("inf")] * 384, [1.0] * 383, [1e308] * 384]
)
def test_invalid_vectors(values):
    with pytest.raises(DocumentError, match="invalid_embedding"):
        normalized_vector(values)


def test_vectors_are_explicitly_normalized():
    vector = normalized_vector([2.0] * DIMENSIONS)
    assert math.isclose(sum(x * x for x in vector), 1.0, abs_tol=1e-8)


def test_cache_missing_and_corrupt_are_controlled(tmp_path):
    with pytest.raises(DocumentError, match="embedding_cache_missing"):
        verify_cache(tmp_path)
    directory = model_path(tmp_path)
    directory.mkdir()
    (directory / "config.json").write_text("corrupt")
    with pytest.raises(DocumentError, match="embedding_cache_corrupt"):
        verify_cache(tmp_path)


def test_prepare_downloads_only_pinned_public_artifacts(tmp_path, monkeypatch):
    import huggingface_hub

    import decisionflow.knowledge.embedding_model as module

    calls = []
    monkeypatch.setattr(
        huggingface_hub, "snapshot_download", lambda *a, **kw: calls.append((a, kw))
    )
    monkeypatch.setattr(module, "verify_cache", lambda path: path)
    module.prepare(tmp_path)
    assert calls[0][1]["revision"] == REVISION
    assert calls[0][1]["token"] is False
    assert calls[0][1]["endpoint"] == "https://huggingface.co"
    assert set(calls[0][1]["allow_patterns"]) == set(FILES)
