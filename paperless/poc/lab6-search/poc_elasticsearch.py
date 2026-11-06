#!/usr/bin/env python3
"""Prova de Conceito (PoC) — Tecnologia B: Elasticsearch 8.15 (BM25 + HNSW dense_vector).

Executa:
  1. Criação do índice `paperless_documents_v1` com analisador em português (`brazilian`) e `dense_vector` HNSW (64 dims);
  2. Indexação em lote (`_bulk` API idempotente por `_id`) de 75 documentos do domínio Paperless-ngx;
  3. Bateria de testes de busca:
     - Texto completo (BM25 `multi_match` com boosts por campo e `highlight`);
     - Filtros básicos e combinados (`bool.filter` com `term` e `range`);
     - Busca semântica vetorial (`knn` nativo sobre grafo HNSW com métrica `cosine`);
     - Busca híbrida (BM25 + `knn` combinados via Reciprocal Rank Fusion - RRF + filtros).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from dataset.generate_dataset import BENCHMARK_QUERIES, embed_text, generate_documents

BASE_DIR = Path(__file__).resolve().parent
DATASET_PATH = BASE_DIR / "dataset" / "documents_75.json"
MAPPING_PATH = BASE_DIR / "mappings" / "elasticsearch_mapping.json"
INDEX_NAME = "paperless_documents_v1"


def es_url() -> str:
    host = os.getenv("ELASTICSEARCH_HOST", "localhost")
    port = int(os.getenv("ELASTICSEARCH_PORT", "9200"))
    return f"http://{host}:{port}"


def es_request(method: str, path: str, body: dict[str, Any] | str | None = None, content_type: str = "application/json") -> Any:
    url = f"{es_url()}{path}"
    data: bytes | None = None
    if body is not None:
        if isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Elasticsearch HTTP {exc.code} on {method} {path}: {err_body}") from exc


def setup_and_index(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """Recria o índice `paperless_documents_v1` e indexa os 75 documentos via `_bulk`."""
    mapping_cfg = json.loads(MAPPING_PATH.read_text(encoding="utf-8"))

    t0 = time.perf_counter()
    try:
        es_request("DELETE", f"/{INDEX_NAME}")
    except RuntimeError:
        pass
    es_request("PUT", f"/{INDEX_NAME}", mapping_cfg)
    schema_ms = round((time.perf_counter() - t0) * 1000, 2)

    lines: list[str] = []
    for d in docs:
        lines.append(json.dumps({"index": {"_index": INDEX_NAME, "_id": str(d["id"])}}, ensure_ascii=False))
        lines.append(json.dumps(d, ensure_ascii=False))
    ndjson_payload = "\n".join(lines) + "\n"

    t1 = time.perf_counter()
    bulk_resp = es_request(
        "POST",
        f"/{INDEX_NAME}/_bulk?refresh=true",
        ndjson_payload,
        content_type="application/x-ndjson",
    )
    index_ms = round((time.perf_counter() - t1) * 1000, 2)
    if bulk_resp.get("errors"):
        raise RuntimeError(f"Erros durante o _bulk no Elasticsearch: {bulk_resp}")

    stats_resp = es_request("GET", f"/{INDEX_NAME}/_stats/docs,store")
    primaries = stats_resp["indices"][INDEX_NAME]["primaries"]
    total_docs = primaries["docs"]["count"]
    size_bytes = primaries["store"]["size_in_bytes"]

    return {
        "engine": "Elasticsearch 8.15.0 (Lucene BM25 + HNSW dense_vector cosine)",
        "documents_indexed": total_docs,
        "schema_creation_ms": schema_ms,
        "indexing_total_ms": index_ms,
        "indexing_per_doc_ms": round(index_ms / max(total_docs, 1), 3),
        "total_size_pretty": f"{round(size_bytes / 1024, 1)} kB",
        "total_size_bytes": size_bytes,
    }


def run_full_text_queries() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for item in BENCHMARK_QUERIES["full_text_queries"]:
        payload = {
            "size": 5,
            "query": {
                "multi_match": {
                    "query": item["query"],
                    "fields": [
                        "title^4",
                        "correspondent.text^2",
                        "document_type.text^2",
                        "content",
                        "notes_text",
                    ],
                    "type": "best_fields",
                }
            },
            "highlight": {
                "pre_tags": ["<mark>"],
                "post_tags": ["</mark>"],
                "fields": {"content": {"fragment_size": 140, "number_of_fragments": 1}},
            },
        }
        t0 = time.perf_counter()
        resp = es_request("POST", f"/{INDEX_NAME}/_search", payload)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        hits = resp["hits"]["hits"]
        top_hits = []
        for h in hits:
            src = h["_source"]
            hl = h.get("highlight", {}).get("content", [src["content"][:120]])[0]
            top_hits.append(
                {
                    "id": src["id"],
                    "title": src["title"],
                    "document_type": src["document_type"],
                    "correspondent": src["correspondent"],
                    "category": src["semantic_category"],
                    "score": round(float(h["_score"]), 4),
                    "highlight": hl,
                }
            )
        top1_match = bool(top_hits and top_hits[0]["category"] == item["expected_category"])
        results.append(
            {
                "id": item["id"],
                "description": item["description"],
                "query": item["query"],
                "expected_category": item["expected_category"],
                "latency_ms": latency_ms,
                "es_took_ms": resp.get("took", 0),
                "hits_count": len(top_hits),
                "top1_expected_category_match": top1_match,
                "top_hits": top_hits[:3],
            }
        )
    return results


def run_filter_queries() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for item in BENCHMARK_QUERIES["filter_queries"]:
        filters: list[dict[str, Any]] = []
        if "document_type" in item:
            filters.append({"term": {"document_type": item["document_type"]}})
        if "correspondent" in item:
            filters.append({"term": {"correspondent": item["correspondent"]}})
        if "tag" in item:
            filters.append({"term": {"tags": item["tag"]}})
        if "created_from" in item:
            filters.append({"range": {"created": {"gte": item["created_from"]}}})
        if "owner_id" in item:
            filters.append({"term": {"owner_id": item["owner_id"]}})

        payload = {
            "size": 5,
            "query": {
                "bool": {
                    "must": [
                        {
                            "multi_match": {
                                "query": item["query"],
                                "fields": ["title^3", "content", "notes_text"],
                            }
                        }
                    ],
                    "filter": filters,
                }
            },
        }
        t0 = time.perf_counter()
        resp = es_request("POST", f"/{INDEX_NAME}/_search", payload)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        top_hits = [
            {
                "id": h["_source"]["id"],
                "title": h["_source"]["title"],
                "document_type": h["_source"]["document_type"],
                "correspondent": h["_source"]["correspondent"],
                "tags": h["_source"]["tags"],
                "created": h["_source"]["created"],
                "owner_id": h["_source"]["owner_id"],
                "score": round(float(h["_score"]), 4),
            }
            for h in resp["hits"]["hits"]
        ]
        results.append(
            {
                "id": item["id"],
                "description": item["description"],
                "query": item["query"],
                "filters": {
                    k: v
                    for k, v in item.items()
                    if k in ("document_type", "correspondent", "tag", "created_from", "owner_id")
                },
                "latency_ms": latency_ms,
                "es_took_ms": resp.get("took", 0),
                "hits_count": len(top_hits),
                "top_hits": top_hits[:3],
            }
        )
    return results


def run_semantic_queries() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for item in BENCHMARK_QUERIES["semantic_queries"]:
        q_vec = embed_text(item["query"])
        knn_payload = {
            "size": 5,
            "knn": {
                "field": "embedding",
                "query_vector": q_vec,
                "k": 5,
                "num_candidates": 50,
            },
        }
        t0 = time.perf_counter()
        resp = es_request("POST", f"/{INDEX_NAME}/_search", knn_payload)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        # Verifica quantos documentos uma busca léxica estrita (AND) encontraria
        strict_payload = {
            "size": 1,
            "query": {
                "multi_match": {
                    "query": item["query"],
                    "fields": ["title", "content"],
                    "operator": "and",
                }
            },
        }
        strict_resp = es_request("POST", f"/{INDEX_NAME}/_search", strict_payload)
        strict_lexical_hits = strict_resp["hits"]["total"]["value"]

        top_hits = []
        for h in resp["hits"]["hits"]:
            src = h["_source"]
            es_score = float(h["_score"])
            # No Elasticsearch, para similarity='cosine', _score = (1 + cosine_sim) / 2
            cosine_sim = round((2.0 * es_score) - 1.0, 4)
            top_hits.append(
                {
                    "id": src["id"],
                    "title": src["title"],
                    "document_type": src["document_type"],
                    "correspondent": src["correspondent"],
                    "category": src["semantic_category"],
                    "es_knn_score": round(es_score, 4),
                    "cosine_similarity": cosine_sim,
                }
            )
        top3_in_category = sum(1 for h in top_hits[:3] if h["category"] == item["expected_category"])
        results.append(
            {
                "id": item["id"],
                "description": item["description"],
                "query": item["query"],
                "expected_category": item["expected_category"],
                "strict_lexical_and_hits": strict_lexical_hits,
                "latency_ms": latency_ms,
                "es_took_ms": resp.get("took", 0),
                "top3_category_precision": round(top3_in_category / 3.0, 2),
                "top_hits": top_hits[:3],
            }
        )
    return results


def run_hybrid_queries() -> list[dict[str, Any]]:
    """Executa Busca Híbrida (BM25 + kNN Vetorial com filtro) combinando rankings por RRF (k=60)."""
    results: list[dict[str, Any]] = []
    for item in BENCHMARK_QUERIES["hybrid_queries"]:
        q_vec = embed_text(item["query"])
        doc_type = item["document_type"]

        fts_payload = {
            "size": 20,
            "query": {
                "bool": {
                    "must": [
                        {
                            "multi_match": {
                                "query": item["query"],
                                "fields": ["title^4", "content", "notes_text"],
                            }
                        }
                    ],
                    "filter": [{"term": {"document_type": doc_type}}],
                }
            },
        }
        knn_payload = {
            "size": 20,
            "knn": {
                "field": "embedding",
                "query_vector": q_vec,
                "k": 20,
                "num_candidates": 50,
                "filter": {"term": {"document_type": doc_type}},
            },
        }

        t0 = time.perf_counter()
        fts_resp = es_request("POST", f"/{INDEX_NAME}/_search", fts_payload)
        knn_resp = es_request("POST", f"/{INDEX_NAME}/_search", knn_payload)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        fts_ranks: dict[int, int] = {}
        docs_by_id: dict[int, dict[str, Any]] = {}
        for idx, h in enumerate(fts_resp["hits"]["hits"], start=1):
            doc_id = h["_source"]["id"]
            fts_ranks[doc_id] = idx
            docs_by_id[doc_id] = h["_source"]

        vec_ranks: dict[int, int] = {}
        vec_sims: dict[int, float] = {}
        for idx, h in enumerate(knn_resp["hits"]["hits"], start=1):
            doc_id = h["_source"]["id"]
            vec_ranks[doc_id] = idx
            vec_sims[doc_id] = round((2.0 * float(h["_score"])) - 1.0, 4)
            docs_by_id[doc_id] = h["_source"]

        combined: list[dict[str, Any]] = []
        for doc_id, src in docs_by_id.items():
            f_rnk = fts_ranks.get(doc_id)
            v_rnk = vec_ranks.get(doc_id)
            rrf = (1.0 / (60 + f_rnk) if f_rnk else 0.0) + (1.0 / (60 + v_rnk) if v_rnk else 0.0)
            combined.append(
                {
                    "id": doc_id,
                    "title": src["title"],
                    "document_type": src["document_type"],
                    "category": src["semantic_category"],
                    "fts_rank": f_rnk if f_rnk else 999,
                    "vec_rank": v_rnk if v_rnk else 999,
                    "cosine_similarity": vec_sims.get(doc_id, 0.0),
                    "rrf_score": round(rrf, 6),
                }
            )
        combined.sort(key=lambda x: (-x["rrf_score"], x["vec_rank"]))

        results.append(
            {
                "id": item["id"],
                "description": item["description"],
                "query": item["query"],
                "filter_document_type": doc_type,
                "expected_category": item["expected_category"],
                "latency_ms": latency_ms,
                "top_hits": combined[:3],
            }
        )
    return results


def execute_elasticsearch_poc() -> dict[str, Any]:
    if not DATASET_PATH.exists():
        docs = generate_documents()
        DATASET_PATH.write_text(json.dumps(docs, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        docs = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    indexing_stats = setup_and_index(docs)
    fts_results = run_full_text_queries()
    filter_results = run_filter_queries()
    semantic_results = run_semantic_queries()
    hybrid_results = run_hybrid_queries()

    all_latencies = [
        r["latency_ms"]
        for group in (fts_results, filter_results, semantic_results, hybrid_results)
        for r in group
    ]

    return {
        "summary": {
            **indexing_stats,
            "avg_query_latency_ms": round(sum(all_latencies) / len(all_latencies), 2),
            "max_query_latency_ms": round(max(all_latencies), 2),
        },
        "full_text_search": fts_results,
        "filtered_search": filter_results,
        "semantic_vector_search": semantic_results,
        "hybrid_rrf_search": hybrid_results,
    }


if __name__ == "__main__":
    report = execute_elasticsearch_poc()
    print(json.dumps(report, ensure_ascii=False, indent=2))
