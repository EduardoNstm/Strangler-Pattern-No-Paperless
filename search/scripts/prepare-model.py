"""Download only immutable ONNX and tokenizer artifacts, with an auditable manifest."""

import hashlib
import json
import sys
from pathlib import Path
from urllib.request import urlopen

from search_service.embeddings import MODEL_FILES, MODEL_ID, MODEL_REPOSITORY, MODEL_REVISION


def prepare(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    checksums = {}
    for remote, local in (("onnx/model.onnx", "model.onnx"), ("tokenizer.json", "tokenizer.json")):
        url = f"https://huggingface.co/{MODEL_REPOSITORY}/resolve/{MODEL_REVISION}/{remote}"
        target = directory / local
        with urlopen(url, timeout=60) as response, target.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
        with target.open("rb") as source:
            checksums[local] = hashlib.file_digest(source, "sha256").hexdigest()
        if checksums[local] != MODEL_FILES[local]:
            raise ValueError("Downloaded model checksum does not match the pinned revision.")
    (directory / "manifest.json").write_text(
        json.dumps({"model_id": MODEL_ID, "sha256": checksums}, indent=2) + "\n", "utf-8"
    )
    print("Pinned multilingual ONNX model prepared.")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
