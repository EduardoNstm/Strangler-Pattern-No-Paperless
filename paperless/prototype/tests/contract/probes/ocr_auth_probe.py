"""Probe executado no container ocr-mock para validar autenticação em POST /v1/ocr-jobs."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

req = urllib.request.Request(
    "http://127.0.0.1:8080/v1/ocr-jobs",
    method="POST",
    data=b"{}",
)
req.add_header("Idempotency-Key", "contract-unauth-check")

try:
    urllib.request.urlopen(req, timeout=10)
    print(json.dumps({"status_code": 200}))
except urllib.error.HTTPError as exc:
    print(json.dumps({"status_code": exc.code}))
