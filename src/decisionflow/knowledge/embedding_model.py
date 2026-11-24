"""Pinned MiniLM artifacts. Runtime reads verified local files; only prepare downloads."""

import hashlib
import json
import math
import os
import threading
from importlib.metadata import version
from pathlib import Path
from typing import Any

from tokenizers import Tokenizer

from decisionflow.knowledge.errors import DocumentError

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
REPOSITORY = "Qdrant/all-MiniLM-L6-v2-onnx"
REVISION = "d13954661f83248295ba75c1ed411eef3b7b936e"
DIMENSIONS = 384
FILES = {
    "config.json": "1b4d8e2a3988377ed8b519a31d8d31025a25f1c5f8606998e8014111438efcd7",
    "model.onnx": "bbd7b466f6d58e646fdc2bd5fd67b2f5e93c0b687011bd4548c420f7bd46f0c5",
    "special_tokens_map.json": "5d5b662e421ea9fac075174bb0688ee0d9431699900b90662acd44b2a350503a",
    "tokenizer.json": "851ca67100d372ca3ae031a6abd168f53489eebfd7d89523f35c5c9b4d372c3c",
    "tokenizer_config.json": "abda01c8c14c5151ae498aceb30db406d6b91242c394fd88d3b6fd5a63a101e6",
    "vocab.txt": "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3",
}
FINGERPRINT = hashlib.sha256(
    json.dumps(
        {
            "model": MODEL,
            "repository": REPOSITORY,
            "revision": REVISION,
            "files": FILES,
            "fastembed": version("fastembed"),
            "onnxruntime": version("onnxruntime"),
            "tokenizers": version("tokenizers"),
            "normalization": "l2-v1",
        },
        sort_keys=True,
    ).encode()
).hexdigest()


def model_path(cache: Path) -> Path:
    return cache / f"minilm-{REVISION}"


def verify_cache(cache: Path) -> Path:
    root = model_path(cache).resolve()
    for name, expected in FILES.items():
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise DocumentError("embedding_cache_missing")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while block := stream.read(1048576):
                digest.update(block)
        if digest.hexdigest() != expected:
            raise DocumentError("embedding_cache_corrupt")
    return root


def prepare(cache: Path) -> Path:
    """Explicit public-artifact download. No document text or credentials are sent."""
    from huggingface_hub import snapshot_download

    root = model_path(cache).resolve()
    snapshot_download(
        REPOSITORY,
        revision=REVISION,
        allow_patterns=list(FILES),
        local_dir=root,
        token=False,
        endpoint="https://huggingface.co",
    )
    return verify_cache(cache)


def normalized_vector(values: list[float]) -> list[float]:
    if len(values) != DIMENSIONS or not all(math.isfinite(x) for x in values):
        raise DocumentError("invalid_embedding")
    norm = math.sqrt(sum(x * x for x in values))
    if not math.isfinite(norm) or norm <= 1e-12:
        raise DocumentError("invalid_embedding")
    return [float(x / norm) for x in values]


class LocalEmbedder:
    """One lazy CPU model per worker; calls are serialized even after task cancellation."""

    def __init__(self, cache: Path, threads: int = 1) -> None:
        self.cache, self.threads = cache, threads
        self.tokenizer: Tokenizer | None = None
        self._model: Any = None
        self._lock = threading.Lock()

    def prepare(self) -> Tokenizer:
        with self._lock:
            if self.tokenizer is None:
                root = verify_cache(self.cache)
                os.environ["TOKENIZERS_PARALLELISM"] = "false"
                tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
                tokenizer.no_truncation()
                tokenizer.no_padding()
                self.tokenizer = tokenizer
            return self.tokenizer

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.prepare()
        with self._lock:
            if self._model is None:
                import onnxruntime  # type: ignore[import-untyped]

                onnxruntime.disable_telemetry_events()
                from fastembed import TextEmbedding

                self._model = TextEmbedding(
                    MODEL,
                    cache_dir=str(verify_cache(self.cache)),
                    specific_model_path=str(model_path(self.cache).resolve()),
                    local_files_only=True,
                    threads=self.threads,
                    providers=["CPUExecutionProvider"],
                    enable_cpu_mem_arena=False,
                )
            assert self.tokenizer is not None
            if any(len(self.tokenizer.encode(text).ids) > 256 for text in texts):
                raise DocumentError("embedding_input_too_long")
            vectors = [
                normalized_vector(vector.tolist())
                for vector in self._model.embed(texts, batch_size=len(texts), parallel=None)
            ]
            if len(vectors) != len(texts):
                raise DocumentError("invalid_embedding")
            return vectors
