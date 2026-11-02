# ruff: noqa: INP001
"""Deterministic mock scenario; real recognition has its own pytest target."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import os
import struct
import sys
import uuid
import zlib
from pathlib import Path

from support.ocr_e2e_harness import correlated_events
from support.ocr_e2e_harness import require
from support.ocr_e2e_harness import run_worker


def _png_chunk(kind, data):
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def _make_png(seed):
    digest = hashlib.sha256(seed).digest()
    raw = bytearray()
    for y in range(16):
        raw.append(0)
        for x in range(16):
            offset = (x * 3 + y * 7) % (len(digest) - 2)
            raw.extend(digest[offset : offset + 3])
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0))
        + _png_chunk(b"IDAT", zlib.compress(raw))
        + _png_chunk(b"IEND", b"")
    )


def mock_archive_sha256():
    require(
        os.environ.get("OCR_ENGINE", "mock") == "mock",
        "MOCK_SCENARIO_ENGINE_MISMATCH",
    )
    repo = Path(os.environ["OCR_REPO"]).expanduser().resolve()
    mock_dir = repo / "services/ocr-mock"
    # Only the mock may obtain deterministic expectations from its implementation.
    # Restore imports/path so collecting the real scenario remains independent.
    previous = {name: sys.modules.pop(name, None) for name in ("server", "engine")}
    previous_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(mock_dir))
    try:
        spec = importlib.util.spec_from_file_location("server", mock_dir / "server.py")
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        return server.PDF_SHA256
    finally:
        sys.dont_write_bytecode = previous_bytecode
        sys.path.remove(str(mock_dir))
        for name, module in previous.items():
            sys.modules.pop(name, None)
            if module is not None:
                sys.modules[name] = module


def test_upload_is_processed_by_acl_mock_and_searchable(
    integration_compose,
    e2e_timeout_seconds,
    e2e_authentication,
):
    result = run_worker(
        integration_compose,
        "ocr_e2e_worker.py",
        e2e_timeout_seconds,
        {
            "OCR_E2E_EXPECTED_ARCHIVE_SHA256": mock_archive_sha256(),
            "OCR_E2E_FILENAME": f"ocr-acl-mock-{uuid.uuid4().hex}.png",
            "OCR_E2E_PNG_BASE64": base64.b64encode(
                _make_png(uuid.uuid4().bytes),
            ).decode("ascii"),
            "OCR_E2E_USERNAME": e2e_authentication["username"],
            "OCR_E2E_PASSWORD": e2e_authentication["password"],
        },
    )
    correlated_events(integration_compose, result)
