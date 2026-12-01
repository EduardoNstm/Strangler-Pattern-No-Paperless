"""Probe HTTP executado dentro da rede Docker contra http://search-service:8000."""

import json
import os
import urllib.error
import urllib.request

BASE = os.environ.get("PAPERLESS_SEARCH_SERVICE_URL", "http://search-service:8000").rstrip("/")
TOKEN = os.environ.get("PAPERLESS_SEARCH_SERVICE_TOKEN", "")


def _call(method: str, path: str, *, auth: bool = False, body: bytes | None = None) -> tuple[int, dict | None]:
    headers = {"Accept": "application/json"}
    if auth and TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{BASE}{path}", data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = None
        return exc.code, parsed


health_status, health_body = _call("GET", "/health/ready", auth=False)
caps_status, caps_body = _call("GET", "/internal/v1/capabilities", auth=True)
unauth_caps_status, _ = _call("GET", "/internal/v1/capabilities", auth=False)
unauth_put_status, _ = _call("PUT", "/internal/v1/index/documents/999999", auth=False, body=b"{}")
unauth_search_status, _ = _call("POST", "/internal/v1/search", auth=False, body=b"{}")

print(
    json.dumps(
        {
            "health_status": health_status,
            "health_body": health_body,
            "capabilities_status": caps_status,
            "capabilities_body": caps_body,
            "unauth_caps_status": unauth_caps_status,
            "unauth_put_status": unauth_put_status,
            "unauth_search_status": unauth_search_status,
        }
    )
)
