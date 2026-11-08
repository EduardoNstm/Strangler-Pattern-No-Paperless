#!/usr/bin/env python3
"""Prova de Conceito (PoC) — Tecnologia A: PostgreSQL 16 + pgvector + Full-Text Search (tsvector/GIN).

Executa:
  1. Criação do esquema Database-per-Service (`sql/init_pgvector.sql`) com extensões `vector` e `unaccent`;
  2. Indexação idempotente de 75 documentos do domínio Paperless-ngx;
  3. Bateria de testes de busca:
     - Texto completo (Full-Text Search com `ts_rank_cd` e realce `ts_headline`);
     - Filtros básicos e combinados (`document_type`, `correspondent`, `tags`, `created`, RBAC `owner_id`);
     - Busca semântica vetorial (similaridade de cosseno `<=>` via índice HNSW);
     - Busca híbrida (Full-Text + Semântica via Reciprocal Rank Fusion - RRF + filtros).
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from dataset.generate_dataset import BENCHMARK_QUERIES, embed_text, generate_documents

BASE_DIR = Path(__file__).resolve().parent
DATASET_PATH = BASE_DIR / "dataset" / "documents_75.json"
SQL_INIT_PATH = BASE_DIR / "sql" / "init_pgvector.sql"


def get_connection() -> psycopg.Connection[dict[str, Any]]:
    host = os.getenv("PGVECTOR_HOST", "localhost")
    port = int(os.getenv("PGVECTOR_PORT", "5433"))
    user = os.getenv("PGVECTOR_USER", "search_svc")
    password = os.getenv("PGVECTOR_PASSWORD", "search_secret_poc")
    dbname = os.getenv("PGVECTOR_DB", "paperless_search_db")
    conninfo = f"host={host} port={port} user={user} password={password} dbname={dbname}"
    return psycopg.connect(conninfo, row_factory=dict_row)


def _build_or_tsquery_str(query_text: str) -> str:
    """Converte termos da consulta em uma expressão OR para to_tsquery('portuguese', ...)."""
    words = re.findall(r"[\wÀ-ÿ]+", query_text.lower())
    clean = [w for w in words if len(w) > 2]
    if not clean:
        return "documento"
    return " | ".join(clean)


def setup_and_index(conn: psycopg.Connection[dict[str, Any]], docs: list[dict[str, Any]]) -> dict[str, Any]:
    """Cria tabela/índices e indexa os 75 documentos medindo o tempo de execução."""
    sql_script = SQL_INIT_PATH.read_text(encoding="utf-8")
    t0 = time.perf_counter()
    with conn.cursor() as cur:
        cur.execute(sql_script)
    conn.commit()
    schema_ms = round((time.perf_counter() - t0) * 1000, 2)

    insert_sql = """
        INSERT INTO search_documents (
            id, title, content, correspondent, document_type, storage_path,
            original_filename, tags, checksum, asn, page_count, created,
            modified, added, owner_id, viewer_ids, notes_text,
            semantic_category, embedding
        ) VALUES (
            %(id)s, %(title)s, %(content)s, %(correspondent)s, %(document_type)s, %(storage_path)s,
            %(original_filename)s, %(tags)s, %(checksum)s, %(asn)s, %(page_count)s, %(created)s,
            %(modified)s, %(added)s, %(owner_id)s, %(viewer_ids)s, %(notes_text)s,
            %(semantic_category)s, %(embedding_str)s::vector
        )
        ON CONFLICT (id) DO UPDATE SET
            title = EXCLUDED.title,
            content = EXCLUDED.content,
            correspondent = EXCLUDED.correspondent,
            document_type = EXCLUDED.document_type,
            tags = EXCLUDED.tags,
            checksum = EXCLUDED.checksum,
            modified = EXCLUDED.modified,
            notes_text = EXCLUDED.notes_text,
            embedding = EXCLUDED.embedding;
    """

    t1 = time.perf_counter()
    with conn.cursor() as cur:
        for d in docs:
            params = dict(d)
            params["embedding_str"] = "[" + ",".join(str(x) for x in d["embedding"]) + "]"
            cur.execute(insert_sql, params)
        cur.execute("ANALYZE search_documents;")
    conn.commit()
    index_ms = round((time.perf_counter() - t1) * 1000, 2)

    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS total FROM search_documents;")
        total_rows = cur.fetchone()["total"]
        cur.execute(
            """
            SELECT
                pg_size_pretty(pg_total_relation_size('search_documents')) AS total_size_pretty,
                pg_total_relation_size('search_documents') AS total_size_bytes,
                pg_size_pretty(pg_indexes_size('search_documents')) AS indexes_size_pretty
            """
        )
        storage = cur.fetchone()

    return {
        "engine": "PostgreSQL 16 + pgvector (GIN tsvector + HNSW vector_cosine_ops)",
        "documents_indexed": total_rows,
        "schema_creation_ms": schema_ms,
        "indexing_total_ms": index_ms,
        "indexing_per_doc_ms": round(index_ms / max(total_rows, 1), 3),
        "total_size_pretty": storage["total_size_pretty"],
        "total_size_bytes": storage["total_size_bytes"],
        "indexes_size_pretty": storage["indexes_size_pretty"],
    }


def run_full_text_queries(conn: psycopg.Connection[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    sql = """
        WITH q AS (
            SELECT to_tsquery('portuguese', %(tsq)s) AS query
        )
        SELECT
            d.id,
            d.title,
            d.correspondent,
            d.document_type,
            d.semantic_category,
            ROUND(ts_rank_cd(d.search_tsv, q.query)::numeric, 4) AS score,
            ts_headline(
                'portuguese',
                d.content,
                q.query,
                'StartSel=<mark>, StopSel=</mark>, MaxWords=22, MinWords=8'
            ) AS highlight
        FROM search_documents d, q
        WHERE d.search_tsv @@ q.query
        ORDER BY score DESC, d.id ASC
        LIMIT 5;
    """
    with conn.cursor() as cur:
        for item in BENCHMARK_QUERIES["full_text_queries"]:
            tsq = _build_or_tsquery_str(item["query"])
            t0 = time.perf_counter()
            cur.execute(sql, {"tsq": tsq})
            rows = cur.fetchall()
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            top_hits = [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "document_type": r["document_type"],
                    "correspondent": r["correspondent"],
                    "category": r["semantic_category"],
                    "score": float(r["score"]),
                    "highlight": r["highlight"],
                }
                for r in rows
            ]
            top1_match = bool(top_hits and top_hits[0]["category"] == item["expected_category"])
            results.append(
                {
                    "id": item["id"],
                    "description": item["description"],
                    "query": item["query"],
                    "expected_category": item["expected_category"],
                    "latency_ms": latency_ms,
                    "hits_count": len(top_hits),
                    "top1_expected_category_match": top1_match,
                    "top_hits": top_hits[:3],
                }
            )
    return results


def run_filter_queries(conn: psycopg.Connection[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    with conn.cursor() as cur:
        for item in BENCHMARK_QUERIES["filter_queries"]:
            tsq = _build_or_tsquery_str(item["query"])
            conditions = ["d.search_tsv @@ to_tsquery('portuguese', %(tsq)s)"]
            params: dict[str, Any] = {"tsq": tsq}

            if "document_type" in item:
                conditions.append("d.document_type = %(document_type)s")
                params["document_type"] = item["document_type"]
            if "correspondent" in item:
                conditions.append("d.correspondent = %(correspondent)s")
                params["correspondent"] = item["correspondent"]
            if "tag" in item:
                conditions.append("%(tag)s = ANY(d.tags)")
                params["tag"] = item["tag"]
            if "created_from" in item:
                conditions.append("d.created >= %(created_from)s::date")
                params["created_from"] = item["created_from"]
            if "owner_id" in item:
                conditions.append("d.owner_id = %(owner_id)s")
                params["owner_id"] = item["owner_id"]

            where_clause = " AND ".join(conditions)
            sql = f"""
                SELECT
                    d.id,
                    d.title,
                    d.correspondent,
                    d.document_type,
                    d.tags,
                    d.created::text AS created,
                    d.owner_id,
                    ROUND(ts_rank_cd(d.search_tsv, to_tsquery('portuguese', %(tsq)s))::numeric, 4) AS score
                FROM search_documents d
                WHERE {where_clause}
                ORDER BY score DESC, d.created DESC
                LIMIT 5;
            """
            t0 = time.perf_counter()
            cur.execute(sql, params)
            rows = cur.fetchall()
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            top_hits = [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "document_type": r["document_type"],
                    "correspondent": r["correspondent"],
                    "tags": r["tags"],
                    "created": r["created"],
                    "owner_id": r["owner_id"],
                    "score": float(r["score"]),
                }
                for r in rows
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
                    "hits_count": len(top_hits),
                    "top_hits": top_hits[:3],
                }
            )
    return results


def run_semantic_queries(conn: psycopg.Connection[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    sql_vec = """
        SELECT
            d.id,
            d.title,
            d.correspondent,
            d.document_type,
            d.semantic_category,
            ROUND((1.0 - (d.embedding <=> %(q_vec)s::vector))::numeric, 4) AS cosine_similarity
        FROM search_documents d
        ORDER BY d.embedding <=> %(q_vec)s::vector ASC
        LIMIT 5;
    """
    sql_strict_lexical = """
        SELECT COUNT(*) AS strict_hits
        FROM search_documents d
        WHERE d.search_tsv @@ plainto_tsquery('portuguese', %(raw_q)s);
    """
    with conn.cursor() as cur:
        for item in BENCHMARK_QUERIES["semantic_queries"]:
            q_vec = embed_text(item["query"])
            q_vec_str = "[" + ",".join(str(x) for x in q_vec) + "]"

            t0 = time.perf_counter()
            cur.execute(sql_vec, {"q_vec": q_vec_str})
            rows = cur.fetchall()
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)

            cur.execute(sql_strict_lexical, {"raw_q": item["query"]})
            strict_lexical_hits = cur.fetchone()["strict_hits"]

            top_hits = [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "document_type": r["document_type"],
                    "correspondent": r["correspondent"],
                    "category": r["semantic_category"],
                    "cosine_similarity": float(r["cosine_similarity"]),
                }
                for r in rows
            ]
            top3_in_category = sum(1 for h in top_hits[:3] if h["category"] == item["expected_category"])
            results.append(
                {
                    "id": item["id"],
                    "description": item["description"],
                    "query": item["query"],
                    "expected_category": item["expected_category"],
                    "strict_lexical_and_hits": strict_lexical_hits,
                    "latency_ms": latency_ms,
                    "top3_category_precision": round(top3_in_category / 3.0, 2),
                    "top_hits": top_hits[:3],
                }
            )
    return results


def run_hybrid_queries(conn: psycopg.Connection[dict[str, Any]]) -> list[dict[str, Any]]:
    """Executa Busca Híbrida combinando Full-Text (GIN) + Semântica (HNSW) via Reciprocal Rank Fusion (RRF k=60)."""
    results: list[dict[str, Any]] = []
    sql = """
        WITH fts AS (
            SELECT
                id,
                ROW_NUMBER() OVER (ORDER BY ts_rank_cd(search_tsv, to_tsquery('portuguese', %(tsq)s)) DESC) AS rnk
            FROM search_documents
            WHERE document_type = %(document_type)s
              AND search_tsv @@ to_tsquery('portuguese', %(tsq)s)
            LIMIT 20
        ),
        vec AS (
            SELECT
                id,
                (1.0 - (embedding <=> %(q_vec)s::vector)) AS sim,
                ROW_NUMBER() OVER (ORDER BY embedding <=> %(q_vec)s::vector ASC) AS rnk
            FROM search_documents
            WHERE document_type = %(document_type)s
            LIMIT 20
        )
        SELECT
            d.id,
            d.title,
            d.document_type,
            d.correspondent,
            d.semantic_category,
            COALESCE(fts.rnk, 999) AS fts_rank,
            COALESCE(vec.rnk, 999) AS vec_rank,
            ROUND(COALESCE(vec.sim, 0)::numeric, 4) AS cosine_similarity,
            ROUND(
                (COALESCE(1.0 / (60 + fts.rnk), 0.0) + COALESCE(1.0 / (60 + vec.rnk), 0.0))::numeric,
                6
            ) AS rrf_score
        FROM vec
        FULL OUTER JOIN fts ON vec.id = fts.id
        JOIN search_documents d ON d.id = COALESCE(vec.id, fts.id)
        ORDER BY rrf_score DESC, vec_rank ASC
        LIMIT 5;
    """
    with conn.cursor() as cur:
        for item in BENCHMARK_QUERIES["hybrid_queries"]:
            tsq = _build_or_tsquery_str(item["query"])
            q_vec = embed_text(item["query"])
            q_vec_str = "[" + ",".join(str(x) for x in q_vec) + "]"

            t0 = time.perf_counter()
            cur.execute(
                sql,
                {
                    "tsq": tsq,
                    "q_vec": q_vec_str,
                    "document_type": item["document_type"],
                },
            )
            rows = cur.fetchall()
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)

            top_hits = [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "document_type": r["document_type"],
                    "category": r["semantic_category"],
                    "fts_rank": int(r["fts_rank"]),
                    "vec_rank": int(r["vec_rank"]),
                    "cosine_similarity": float(r["cosine_similarity"]),
                    "rrf_score": float(r["rrf_score"]),
                }
                for r in rows
            ]
            results.append(
                {
                    "id": item["id"],
                    "description": item["description"],
                    "query": item["query"],
                    "filter_document_type": item["document_type"],
                    "expected_category": item["expected_category"],
                    "latency_ms": latency_ms,
                    "top_hits": top_hits[:3],
                }
            )
    return results


def execute_pgvector_poc() -> dict[str, Any]:
    if not DATASET_PATH.exists():
        docs = generate_documents()
        DATASET_PATH.write_text(json.dumps(docs, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        docs = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    with get_connection() as conn:
        indexing_stats = setup_and_index(conn, docs)
        fts_results = run_full_text_queries(conn)
        filter_results = run_filter_queries(conn)
        semantic_results = run_semantic_queries(conn)
        hybrid_results = run_hybrid_queries(conn)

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
    report = execute_pgvector_poc()
    print(json.dumps(report, ensure_ascii=False, indent=2))
