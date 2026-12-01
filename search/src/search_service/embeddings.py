"""Pinned multilingual MiniLM, ONNX CPU, mean pooling and L2 normalization."""

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from search_service.errors import SearchUnavailable

MODEL_REPOSITORY = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MODEL_REVISION = "8d6b950845285729817bf8e1af1861502c2fed0c"
MODEL_ID = f"{MODEL_REPOSITORY}@{MODEL_REVISION}:onnx-mean-l2-384-v1"
DIMENSIONS = 384
MAX_TOKENS = 128
MAX_CHUNKS = 64
MODEL_FILES = {
    "model.onnx": "10f7a088420252b26caf819236ca2c9d2987afd0fc06fec7553b542a5655a05a",
    "tokenizer.json": "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8",
}


class Embeddings:
    def __init__(self, directory: Path | None) -> None:
        self.directory = directory
        self.session: Any = None
        self.tokenizer: Any = None
        self.lock = asyncio.Lock()

    @property
    def ready(self) -> bool:
        return self.session is not None

    def load(self) -> None:
        if self.directory is None:
            return
        import onnxruntime as ort  # type: ignore[import-untyped]
        from tokenizers import Tokenizer  # type: ignore[import-untyped]

        manifest = json.loads((self.directory / "manifest.json").read_text("utf-8"))
        if manifest["model_id"] != MODEL_ID or manifest["sha256"] != MODEL_FILES:
            raise ValueError("Embedding model identity mismatch.")
        for name in ("model.onnx", "tokenizer.json"):
            with (self.directory / name).open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            if digest != manifest["sha256"][name]:
                raise ValueError("Embedding artifact checksum mismatch.")
        self.tokenizer = Tokenizer.from_file(str(self.directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=MAX_TOKENS)
        self.tokenizer.enable_padding(length=MAX_TOKENS)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            str(self.directory / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )

    def _encode(self, text: str) -> list[float]:
        import numpy as np

        # Deterministic document segmentation. Bounded to 64 chunks, 128 model tokens each.
        # Title and the beginning of OCR are always represented; no synthetic fallback.
        first = self.tokenizer.encode(text)
        encoded = [first, *first.overflowing[: MAX_CHUNKS - 1]]
        inputs = {
            "input_ids": np.asarray([e.ids for e in encoded], dtype=np.int64),
            "attention_mask": np.asarray([e.attention_mask for e in encoded], dtype=np.int64),
            "token_type_ids": np.asarray([e.type_ids for e in encoded], dtype=np.int64),
        }
        names = {i.name for i in self.session.get_inputs()}
        output = self.session.run(None, {k: v for k, v in inputs.items() if k in names})[0]
        mask = inputs["attention_mask"][..., None]
        vector = (output * mask).sum(axis=(0, 1)) / mask.sum().clip(min=1)
        norm = np.linalg.norm(vector)
        if vector.shape != (DIMENSIONS,) or not np.isfinite(norm) or norm <= 0:
            raise SearchUnavailable()
        return list(map(float, vector / norm))

    async def encode(self, text: str) -> list[float]:
        if not self.ready:
            raise SearchUnavailable()
        async with self.lock:
            return await asyncio.to_thread(self._encode, text)
