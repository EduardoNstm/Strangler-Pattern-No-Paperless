"""Inspect the installed SEARCH application offline; never replace its use cases."""
# ruff: noqa: INP001, T201

import http.client
import json
import os
import socket
import subprocess
import sys
import time
import uuid

from search_service.app import create_app


def resolve(schema, document):
    while "$ref" in schema:
        schema = document["components"]["schemas"][schema["$ref"].split("/")[-1]]
    return schema


def inspect_contract():
    # Ignore image-baked deployment configuration, including a production
    # environment or backend URL. This process cannot access any network.
    os.environ.update(
        SEARCH_ENVIRONMENT="test",
        SEARCH_SERVICE_CREDENTIALS="{}",
        SEARCH_OPENSEARCH_URL="http://127.0.0.1:1",
        OTEL_SDK_DISABLED="true",
    )
    document = create_app().openapi()
    paths = document["paths"]
    path = "/internal/v1/index/documents/{document_id}"
    put = paths.get(path, {}).get("put", {})
    delete = paths.get(path, {}).get("delete", {})
    body = put.get("requestBody", {}).get("content", {}).get("application/json", {})
    request = resolve(body.get("schema", {}), document)
    receipt = resolve(
        put.get("responses", {})
        .get("200", {})
        .get("content", {})
        .get("application/json", {})
        .get("schema", {}),
        document,
    )
    return {
        "operations": sorted(
            f"{method.upper()} {url}"
            for url, item in paths.items()
            for method in item
            if method in {"get", "put", "post", "delete"}
        ),
        "upsert_fields": sorted(request.get("properties", {})),
        "upsert_required": sorted(request.get("required", [])),
        "upsert_extra_forbidden": request.get("additionalProperties") is False,
        "receipt_fields": sorted(receipt.get("properties", {})),
        "receipt_extra_forbidden": receipt.get("additionalProperties") is False,
        "delete_parameters": sorted(
            p["name"] for p in delete.get("parameters", []) if p.get("in") == "query"
        ),
    }


def inspect_http():
    """Real loopback HTTP, with no backend/network or shared document storage.

    A compatible write may return 503 because OpenSearch is intentionally absent.
    A 422 proves that the ACL's real request shape is rejected before persistence.
    This probe never establishes successful indexing or a complete E2E.
    """
    token = uuid.uuid4().hex + uuid.uuid4().hex
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    environment = {
        **os.environ,
        "SEARCH_HOST": "127.0.0.1",
        "SEARCH_PORT": str(port),
        "SEARCH_ENVIRONMENT": "test",
        "SEARCH_SERVICE_CREDENTIALS": json.dumps(
            {
                "paperless": {
                    "token": token,
                    "permissions": ["search:read", "search:index", "search:delete"],
                },
            },
        ),
        "SEARCH_OPENSEARCH_URL": "http://127.0.0.1:1",
        "SEARCH_OPENSEARCH_TIMEOUT_SECONDS": "0.2",
        "SEARCH_OPENSEARCH_MAX_RETRIES": "0",
        "OTEL_SDK_DISABLED": "true",
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "search_service"],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def request(method, path, body=None, credential=token):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        request_id = str(uuid.uuid4())
        try:
            connection.request(
                method,
                path,
                body=json.dumps(body).encode() if body is not None else None,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + credential,
                    "X-Request-ID": request_id,
                },
            )
            response = connection.getresponse()
            response.read()
            return {
                "status": response.status,
                "request_id_echo": response.getheader("X-Request-ID") == request_id,
            }
        finally:
            connection.close()

    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if process.poll() is not None:
                return {"startup": "failed"}
            try:
                live = request("GET", "/health/live")
                if live["status"] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.1)
        else:
            return {"startup": "timeout"}
        query = {
            "query": "test01probe",
            "authorization_scope": {"allowed_document_ids": []},
        }
        return {
            "live": live,
            "invalid_m2m": request(
                "POST",
                "/internal/v1/search",
                query,
                "invalid-test-credential",
            ),
            "empty_authorized_scope": request("POST", "/internal/v1/search", query),
            "acl_upsert": request(
                "PUT",
                "/internal/v1/index/documents/1",
                {
                    "source_version": 1,
                    "title": "test01probe",
                    "content": "",
                    "created_at": "2026-06-15T00:00:00Z",
                    "modified_at": "2026-06-15T00:00:00Z",
                    "correspondent_id": None,
                    "document_type_id": None,
                    "tag_ids": [],
                    "owner_id": None,
                },
            ),
            "acl_delete": request(
                "DELETE",
                "/internal/v1/index/documents/1?source_version=1",
            ),
        }
    finally:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


if __name__ == "__main__":
    print(json.dumps({**inspect_contract(), "http": inspect_http()}))
