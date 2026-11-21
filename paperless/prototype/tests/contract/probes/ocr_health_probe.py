"""Probe executado no container ocr-mock para validar o contrato GET /health."""

from __future__ import annotations

import json
import urllib.request

resp = urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=15)
body = json.loads(resp.read().decode("utf-8"))
print(json.dumps({"status_code": resp.status, "body": body}))
