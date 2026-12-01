"""Stable identity of the Git checkout's build inputs, including local changes."""

# ruff: noqa: INP001

import hashlib
import subprocess
from pathlib import Path


def fingerprint(root):
    root = Path(root).resolve()
    paths = (
        subprocess.check_output(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            timeout=30,
            stderr=subprocess.DEVNULL,
        )
        .decode("utf-8")
        .split("\0")
    )
    digest = hashlib.sha256(b"lilly-source-v1\0")
    for name in sorted(set(paths) - {""}):
        # Paperless ships its frontend from a digest-pinned base image. Neither
        # collectstatic output nor the local compiled frontend is copied into
        # our images; hashing all language bundles would measure unused files.
        if name.startswith(("static/", "src/documents/static/frontend/")):
            continue
        path = root / name
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix.lower() in {".md", ".log"} or (
            path.name.startswith(".env") and not path.name.endswith(".example")
        ):
            continue
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
