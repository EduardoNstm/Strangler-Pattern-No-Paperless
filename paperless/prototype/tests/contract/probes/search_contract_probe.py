"""Probe executado no container paperless para validar o contrato Search."""

import json
import os

from pydantic import ValidationError

from documents.search.remote.checksum import search_payload_hash
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.schemas import DocumentPayload
from documents.search.remote.schemas import SearchAuthorizationScope
from documents.search.remote.schemas import SearchRequest
from documents.search.routing import search_mode

contract = json.loads(os.environ["SEARCH_CONTRACT_JSON"])
vectors = contract.get("checksum_vectors", [])

checksum_results = []
for vec in vectors:
    doc_id = int(vec["document_id"])
    payload = DocumentPayload.model_validate_json(json.dumps(vec["payload"]))
    actual_hash = search_payload_hash(doc_id, payload)
    expected_hash = vec["payload_checksum"]
    checksum_results.append(
        {
            "document_id": doc_id,
            "expected": expected_hash,
            "actual": actual_hash,
            "matched": actual_hash == expected_hash,
        }
    )

# Valida rejeicao estrita de campos extras no contrato SearchRequest (extra="forbid")
extra_rejected = False
try:
    SearchRequest.model_validate(
        {
            "query": "contrato",
            "authorization_scope": {"user_id": 1, "allowed_document_ids": [1]},
            "unexpected_field": True,
        }
    )
except ValidationError:
    extra_rejected = True

valid_req = SearchRequest(
    query="contrato",
    authorization_scope=SearchAuthorizationScope(user_id=1, allowed_document_ids=(1, 2)),
)

mode = search_mode()
cfg = SearchServiceConfig.from_settings()

print(
    json.dumps(
        {
            "contract_version": contract.get("contract_version"),
            "checksum_algorithm": contract.get("checksum_algorithm"),
            "vector_count": len(checksum_results),
            "all_checksums_matched": all(r["matched"] for r in checksum_results),
            "extra_field_rejected": extra_rejected,
            "search_request_query": valid_req.query,
            "search_mode": mode,
            "external_indexing_enabled": cfg.external_indexing_enabled,
            "search_service_url_configured": bool(cfg.url),
        }
    )
)
