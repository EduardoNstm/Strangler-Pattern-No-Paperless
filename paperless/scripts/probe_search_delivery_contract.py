"""Probe a disposable SEARCH instance against the existing Paperless ACL.

Never use against shared/production data: this writes and deletes a unique test
document. Every response is real HTTP; incomplete receipts remain failures.
"""
# ruff: noqa: INP001, T201

from __future__ import annotations

import argparse
import json
import os
import uuid
from datetime import UTC
from datetime import datetime
from pathlib import Path

import httpx
from pydantic import ValidationError

from documents.search.remote.checksum import search_payload_hash
from documents.search.remote.schemas import CapabilitiesResponse
from documents.search.remote.schemas import DocumentPayload
from documents.search.remote.schemas import DocumentReceipt
from documents.search.remote.schemas import SearchAuthorizationScope
from documents.search.remote.schemas import SearchRequest
from documents.search.remote.schemas import SearchResponse


def probe(url: str, token: str) -> dict:
    document_id = 1_000_000_000 + uuid.uuid4().int % 1_000_000_000
    marker = "deliveryprobe" + uuid.uuid4().hex
    now = datetime.now(UTC)
    payload = DocumentPayload(
        title=marker,
        content=marker,
        created_at=now,
        modified_at=now,
        correspondent_id=None,
        document_type_id=None,
        owner_id=None,
        tag_ids=[],
        source_version=1,
    )
    scope = SearchAuthorizationScope(user_id=1, allowed_document_ids=(document_id,))
    query = SearchRequest(query=marker, authorization_scope=scope)
    observations = []
    with httpx.Client(
        base_url=url.rstrip("/") + "/",
        timeout=20,
        trust_env=False,
    ) as client:

        def request(
            name,
            method,
            path,
            expected,
            *,
            dto=None,
            credential=token,
            params=None,
        ):
            headers = {"Accept": "application/json", "X-Request-ID": str(uuid.uuid4())}
            if credential:
                headers["Authorization"] = "Bearer " + credential
            if dto is not None:
                headers["Content-Type"] = "application/json"
            response = client.request(
                method,
                path,
                headers=headers,
                params=params,
                content=dto.model_dump_json().encode() if dto is not None else None,
            )
            try:
                body = response.json()
            except ValueError:
                body = None
            # CI retains operational outcomes only, never result snippets, OCR,
            # query echoes, free-form errors or arbitrary response headers.
            observation = {
                "check": name,
                "method": method,
                "path": path,
                "expected_status": expected,
                "actual_status": response.status_code,
                "passed": response.status_code == expected,
                "body_type": "object" if isinstance(body, dict) else "empty",
            }
            observations.append(observation)
            return response, observation

        def upsert(name, value, *, expected=200):
            response, observation = request(
                name,
                "PUT",
                f"internal/v1/index/documents/{document_id}",
                expected,
                dto=value,
            )
            if response.status_code == expected == 200:
                try:
                    receipt = DocumentReceipt.model_validate_json(response.content)
                    observation["receipt_valid"] = (
                        receipt.document_id == document_id
                        and receipt.source_version == value.source_version
                        and receipt.payload_checksum
                        == search_payload_hash(document_id, value)
                    )
                except ValidationError:
                    observation["receipt_valid"] = False
                observation["passed"] &= observation["receipt_valid"]

        request(
            "m2m_missing",
            "PUT",
            f"internal/v1/index/documents/{document_id}",
            401,
            dto=payload,
            credential="",
        )
        request(
            "m2m_wrong",
            "PUT",
            f"internal/v1/index/documents/{document_id}",
            401,
            dto=payload,
            credential="invalid-probe-token-000000000000000000000000",
        )
        response, observation = request(
            "capabilities",
            "GET",
            "internal/v1/capabilities",
            200,
        )
        try:
            capabilities = CapabilitiesResponse.model_validate_json(response.content)
            observation["passed"] &= all(
                capabilities.capabilities.model_dump().values(),
            )
        except ValidationError:
            observation["passed"] = False
        upsert("upsert_v1", payload)
        upsert(
            "invalid_revision",
            payload.model_copy(update={"source_version": 0}),
            expected=422,
        )
        upsert("idempotent_upsert_v1", payload)
        upsert(
            "same_version_different_payload",
            payload.model_copy(update={"title": "different"}),
            expected=409,
        )
        upsert("upsert_v2", payload.model_copy(update={"source_version": 2}))
        upsert("stale_upsert_v1", payload, expected=409)
        response, observation = request(
            "query_indexed_document",
            "POST",
            "internal/v1/search",
            200,
            dto=query,
        )
        try:
            result = SearchResponse.model_validate_json(response.content)
            observation["passed"] &= result.pagination.total == 1 and [
                hit.document_id for hit in result.results
            ] == [document_id]
        except ValidationError:
            observation["passed"] = False
        for name in ("delete_v3", "idempotent_delete_v3"):
            response, observation = request(
                name,
                "DELETE",
                f"internal/v1/index/documents/{document_id}",
                204,
                params={"source_version": 3},
            )
            observation["passed"] &= not response.content
        upsert("stale_upsert_after_tombstone", payload, expected=409)
        response, observation = request(
            "query_after_delete",
            "POST",
            "internal/v1/search",
            200,
            dto=query,
        )
        try:
            result = SearchResponse.model_validate_json(response.content)
            observation["passed"] &= result.pagination.total == 0 and not result.results
        except ValidationError:
            observation["passed"] = False
        request("unknown_endpoint", "GET", "internal/v1/nonexistent-probe", 404)
    compatible = all(observation["passed"] for observation in observations)
    return {
        "status": "compatible"
        if compatible
        else "BLOQUEADO — imagem SEARCH compatível indisponível",
        "document_id": document_id,
        "contract": "Paperless ACL 1.0; no acceptance of incomplete receipts",
        "observations": observations,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = probe(args.url, os.environ["PAPERLESS_SEARCH_SERVICE_TOKEN"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(result["status"])
    return 0 if result["status"] == "compatible" else 1


if __name__ == "__main__":
    raise SystemExit(main())
