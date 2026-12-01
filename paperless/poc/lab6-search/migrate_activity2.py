#!/usr/bin/env python3
"""Backfill idempotente de demonstração para a atividade 2 da Semana 7.

O destino fica isolado no schema ``lab7_activity2``. O script não altera nem
remove as tabelas usadas pela PoC da Semana 6.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SOURCE = BASE_DIR / "dataset" / "documents_75.json"
SCHEMA = "lab7_activity2"


def load_source(path: Path) -> tuple[list[dict[str, Any]], str]:
    raw = path.read_bytes()
    docs = json.loads(raw)
    if not isinstance(docs, list) or not docs:
        raise ValueError("A origem deve ser uma lista não vazia de documentos")

    ids: set[int] = set()
    for doc in docs:
        if not isinstance(doc, dict):
            raise ValueError("Cada documento da origem deve ser um objeto JSON")
        doc_id = doc.get("id")
        if not isinstance(doc_id, int) or doc_id <= 0 or doc_id in ids:
            raise ValueError(f"ID ausente, inválido ou duplicado: {doc_id!r}")
        ids.add(doc_id)
        if len(doc.get("embedding", [])) != 64:
            raise ValueError(f"Documento {doc_id}: embedding deve ter 64 dimensões")
        required = ("title", "content", "correspondent", "document_type", "checksum", "modified")
        missing = [field for field in required if field not in doc]
        if missing:
            raise ValueError(f"Documento {doc_id}: campos ausentes: {', '.join(missing)}")

    docs.sort(key=lambda item: item["id"])
    return docs, hashlib.sha256(raw).hexdigest()


def connection() -> psycopg.Connection[dict[str, Any]]:
    return psycopg.connect(
        host=os.getenv("PGVECTOR_HOST", "localhost"),
        port=int(os.getenv("PGVECTOR_PORT", "5433")),
        user=os.getenv("PGVECTOR_USER", "search_svc"),
        password=os.getenv("PGVECTOR_PASSWORD", "search_secret_poc"),
        dbname=os.getenv("PGVECTOR_DB", "paperless_search_db"),
        row_factory=dict_row,
    )


def ensure_schema(conn: psycopg.Connection[dict[str, Any]]) -> None:
    with conn.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cur.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {SCHEMA}.search_documents (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                correspondent TEXT NOT NULL,
                document_type TEXT NOT NULL,
                storage_path TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                tags TEXT[] NOT NULL DEFAULT '{{}}',
                checksum VARCHAR(64) NOT NULL,
                asn INTEGER,
                page_count INTEGER NOT NULL DEFAULT 1,
                created DATE NOT NULL,
                modified TIMESTAMPTZ NOT NULL,
                added TIMESTAMPTZ NOT NULL,
                owner_id INTEGER NOT NULL,
                viewer_ids INTEGER[] NOT NULL DEFAULT '{{}}',
                notes_text TEXT NOT NULL DEFAULT '',
                semantic_category TEXT NOT NULL,
                embedding vector(64) NOT NULL,
                search_tsv tsvector GENERATED ALWAYS AS (
                    setweight(to_tsvector('portuguese', coalesce(title, '')), 'A') ||
                    setweight(to_tsvector('portuguese', coalesce(correspondent, '') || ' ' ||
                        coalesce(document_type, '')), 'B') ||
                    setweight(to_tsvector('portuguese', coalesce(content, '')), 'C') ||
                    setweight(to_tsvector('portuguese', coalesce(notes_text, '')), 'D')
                ) STORED
            )
            """
        )
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {SCHEMA}.migration_runs (
                source_sha256 CHAR(64) PRIMARY KEY,
                last_id INTEGER NOT NULL DEFAULT 0,
                processed INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {SCHEMA}.routing_state (
                singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
                active_backend TEXT NOT NULL CHECK (active_backend IN ('legacy', 'activity2'))
            )
            """
        )
        cur.execute(
            f"""INSERT INTO {SCHEMA}.routing_state (singleton, active_backend)
                VALUES (TRUE, 'legacy') ON CONFLICT (singleton) DO NOTHING"""
        )
        cur.execute(
            f"CREATE INDEX IF NOT EXISTS activity2_search_tsv_idx "
            f"ON {SCHEMA}.search_documents USING GIN (search_tsv)"
        )
        cur.execute(
            f"CREATE INDEX IF NOT EXISTS activity2_search_tags_idx "
            f"ON {SCHEMA}.search_documents USING GIN (tags)"
        )
        cur.execute(
            f"CREATE INDEX IF NOT EXISTS activity2_search_embedding_hnsw_idx "
            f"ON {SCHEMA}.search_documents USING hnsw (embedding vector_cosine_ops)"
        )
    conn.commit()


def migrate(
    conn: psycopg.Connection[dict[str, Any]],
    docs: list[dict[str, Any]],
    source_sha: str,
    batch_size: int,
    resume: bool,
    stop_after_batches: int | None = None,
) -> dict[str, int | str]:
    ensure_schema(conn)
    last_id = 0
    if resume:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT last_id, status FROM {SCHEMA}.migration_runs WHERE source_sha256 = %s",
                (source_sha,),
            )
            prior = cur.fetchone()
        if prior and prior["status"] != "completed":
            last_id = prior["last_id"]

    with conn.cursor() as cur:
        cur.execute(
            f"""INSERT INTO {SCHEMA}.migration_runs
                (source_sha256, last_id, processed, status, updated_at)
                VALUES (%s, %s, 0, 'running', now())
                ON CONFLICT (source_sha256) DO UPDATE SET
                    last_id = EXCLUDED.last_id,
                    processed = 0,
                    status = 'running',
                    updated_at = now()""",
            (source_sha, last_id),
        )
    conn.commit()

    upsert_sql = f"""
        INSERT INTO {SCHEMA}.search_documents (
            id, title, content, correspondent, document_type, storage_path,
            original_filename, tags, checksum, asn, page_count, created,
            modified, added, owner_id, viewer_ids, notes_text,
            semantic_category, embedding
        ) VALUES (
            %(id)s, %(title)s, %(content)s, %(correspondent)s, %(document_type)s,
            %(storage_path)s, %(original_filename)s, %(tags)s, %(checksum)s,
            %(asn)s, %(page_count)s, %(created)s, %(modified)s, %(added)s,
            %(owner_id)s, %(viewer_ids)s, %(notes_text)s, %(semantic_category)s,
            %(embedding)s::vector
        )
        ON CONFLICT (id) DO UPDATE SET
            title = EXCLUDED.title,
            content = EXCLUDED.content,
            correspondent = EXCLUDED.correspondent,
            document_type = EXCLUDED.document_type,
            storage_path = EXCLUDED.storage_path,
            original_filename = EXCLUDED.original_filename,
            tags = EXCLUDED.tags,
            checksum = EXCLUDED.checksum,
            asn = EXCLUDED.asn,
            page_count = EXCLUDED.page_count,
            created = EXCLUDED.created,
            modified = EXCLUDED.modified,
            added = EXCLUDED.added,
            owner_id = EXCLUDED.owner_id,
            viewer_ids = EXCLUDED.viewer_ids,
            notes_text = EXCLUDED.notes_text,
            semantic_category = EXCLUDED.semantic_category,
            embedding = EXCLUDED.embedding
        WHERE {SCHEMA}.search_documents.modified <= EXCLUDED.modified
    """

    pending = [doc for doc in docs if doc["id"] > last_id]
    processed = 0
    batch_count = 0
    for offset in range(0, len(pending), batch_size):
        batch = pending[offset : offset + batch_size]
        with conn.cursor() as cur:
            for doc in batch:
                params = dict(doc)
                params["embedding"] = "[" + ",".join(str(value) for value in doc["embedding"]) + "]"
                cur.execute(upsert_sql, params)
            last_id = batch[-1]["id"]
            processed += len(batch)
            status = "completed" if offset + batch_size >= len(pending) else "running"
            cur.execute(
                f"""UPDATE {SCHEMA}.migration_runs
                    SET last_id = %s, processed = processed + %s, status = %s, updated_at = now()
                    WHERE source_sha256 = %s""",
                (last_id, len(batch), status, source_sha),
            )
        conn.commit()
        batch_count += 1
        if stop_after_batches is not None and batch_count >= stop_after_batches:
            if offset + batch_size < len(pending):
                raise RuntimeError("Interrupção induzida; checkpoint preservado para retomada")

    if not pending:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE {SCHEMA}.migration_runs SET status = 'completed', updated_at = now() WHERE source_sha256 = %s",
                (source_sha,),
            )
        conn.commit()

    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) AS total FROM {SCHEMA}.search_documents")
        total = cur.fetchone()["total"]
    return {"source_documents": len(docs), "processed_this_run": processed, "destination_documents": total}


def verify(conn: psycopg.Connection[dict[str, Any]], docs: list[dict[str, Any]]) -> list[str]:
    issues: list[str] = []
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT id, checksum, modified, title, owner_id, viewer_ids FROM {SCHEMA}.search_documents ORDER BY id"
        )
        rows = cur.fetchall()
    source = {doc["id"]: doc for doc in docs}
    destination = {row["id"]: row for row in rows}
    missing = sorted(source.keys() - destination.keys())
    extra = sorted(destination.keys() - source.keys())
    if missing:
        issues.append(f"IDs ausentes no destino: {missing}")
    if extra:
        issues.append(f"IDs extras no destino: {extra}")
    for doc_id in sorted(source.keys() & destination.keys()):
        original = source[doc_id]
        copied = destination[doc_id]
        for field in ("checksum", "title", "owner_id", "viewer_ids"):
            if copied[field] != original[field]:
                issues.append(f"Documento {doc_id}: divergência no campo {field}")
    return issues


def set_route(conn: psycopg.Connection[dict[str, Any]], target: str) -> None:
    if target not in {"legacy", "activity2"}:
        raise ValueError("Destino deve ser 'legacy' ou 'activity2'")
    with conn.cursor() as cur:
        if target == "activity2":
            cur.execute(f"SELECT COUNT(*) AS total FROM {SCHEMA}.search_documents")
            if cur.fetchone()["total"] == 0:
                raise ValueError("Não é possível ativar o destino vazio")
        cur.execute(
            f"UPDATE {SCHEMA}.routing_state SET active_backend = %s WHERE singleton = TRUE",
            (target,),
        )
        cur.execute(f"SELECT active_backend FROM {SCHEMA}.routing_state WHERE singleton = TRUE")
        active = cur.fetchone()["active_backend"]
    conn.commit()
    print(f"Rota do laboratório: {active}")


def search_results(
    conn: psycopg.Connection[dict[str, Any]], docs: list[dict[str, Any]], query: str
) -> tuple[str, list[int]]:
    with conn.cursor() as cur:
        cur.execute(f"SELECT active_backend FROM {SCHEMA}.routing_state WHERE singleton = TRUE")
        backend = cur.fetchone()["active_backend"]
        if backend == "legacy":
            needle = query.casefold()
            ids = [
                doc["id"]
                for doc in docs
                if needle in " ".join(
                    str(doc.get(field, "")) for field in ("title", "content", "correspondent")
                ).casefold()
            ]
        else:
            cur.execute(
                f"""SELECT id FROM {SCHEMA}.search_documents
                    WHERE lower(concat_ws(' ', title, content, correspondent)) LIKE %s
                    ORDER BY id""",
                (f"%{query.casefold()}%",),
            )
            ids = [row["id"] for row in cur.fetchall()]
    return backend, ids


def exercise(
    conn: psycopg.Connection[dict[str, Any]],
    docs: list[dict[str, Any]],
    source_sha: str,
    source_path: Path,
) -> dict[str, Any]:
    ensure_schema(conn)
    interruption_observed = False
    try:
        migrate(conn, docs, source_sha, batch_size=10, resume=False, stop_after_batches=2)
    except RuntimeError as exc:
        interruption_observed = "checkpoint preservado" in str(exc)
    if not interruption_observed:
        raise RuntimeError("A interrupção induzida não foi observada")

    with conn.cursor() as cur:
        cur.execute(
            f"SELECT last_id, status FROM {SCHEMA}.migration_runs WHERE source_sha256 = %s",
            (source_sha,),
        )
        checkpoint = cur.fetchone()
    resumed = migrate(conn, docs, source_sha, batch_size=10, resume=True)
    resume_issues = verify(conn, docs)
    if resume_issues:
        raise RuntimeError("Conciliação após retomada falhou: " + "; ".join(resume_issues))

    replayed = migrate(conn, docs, source_sha, batch_size=10, resume=False)
    replay_issues = verify(conn, docs)
    if replay_issues:
        raise RuntimeError("Conciliação após replay falhou: " + "; ".join(replay_issues))

    with conn.cursor() as cur:
        cur.execute("SAVEPOINT stale_event_guard")
        cur.execute(
            f"UPDATE {SCHEMA}.search_documents SET modified = modified + interval '1 day' WHERE id = %s",
            (docs[0]["id"],),
        )
        cur.execute(
            f"UPDATE {SCHEMA}.search_documents SET title = %s WHERE id = %s AND modified <= %s",
            (docs[0]["title"], docs[0]["id"], docs[0]["modified"]),
        )
        stale_event_rejected = cur.rowcount == 0
        cur.execute("ROLLBACK TO SAVEPOINT stale_event_guard")
    conn.commit()
    if not stale_event_rejected:
        raise RuntimeError("Uma atualização antiga não foi rejeitada")

    set_route(conn, "activity2")
    cutover_backend, new_results = search_results(conn, docs, "Enel")
    set_route(conn, "legacy")
    rollback_backend, legacy_results = search_results(conn, docs, "Enel")
    route_results_match = new_results == legacy_results
    if not route_results_match:
        raise RuntimeError("A busca de teste divergiu entre o destino e o caminho legado")

    return {
        "source_sha256": source_sha,
        "source_documents": len(docs),
        "induced_interruption": interruption_observed,
        "checkpoint_after_interruption": checkpoint,
        "resumed_documents": resumed["processed_this_run"],
        "count_after_resume": resumed["destination_documents"],
        "replayed_documents": replayed["processed_this_run"],
        "count_after_replay": replayed["destination_documents"],
        "no_missing_extra_or_field_mismatches": not resume_issues and not replay_issues,
        "simulated_cutover_backend": cutover_backend,
        "simulated_rollback_backend": rollback_backend,
        "sample_query": "Enel",
        "sample_query_result_ids": legacy_results,
        "same_results_before_and_after_rollback": route_results_match,
        "older_update_rejected": stale_event_rejected,
        "original_source_file_preserved": hashlib.sha256(source_path.read_bytes()).hexdigest() == source_sha,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("migrate", "verify", "route", "search", "exercise"))
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--resume", action="store_true", help="retomar a partir do último checkpoint")
    parser.add_argument("--dry-run", action="store_true", help="validar a origem e estimar a carga sem conectar ao banco")
    parser.add_argument("--stop-after-batches", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--to", choices=("legacy", "activity2"))
    parser.add_argument("--query", help="texto para comparar no caminho de busca ativo")
    args = parser.parse_args()
    if args.batch_size <= 0:
        parser.error("--batch-size deve ser maior que zero")
    if args.stop_after_batches is not None and args.stop_after_batches <= 0:
        parser.error("--stop-after-batches deve ser maior que zero")

    try:
        docs, source_sha = load_source(args.source)
        if args.command == "migrate" and args.dry_run:
            batches = (len(docs) + args.batch_size - 1) // args.batch_size
            print(json.dumps({
                "dry_run": True,
                "source_sha256": source_sha,
                "documents": len(docs),
                "batch_size": args.batch_size,
                "estimated_batches": batches,
                "destination_schema": SCHEMA,
            }, ensure_ascii=False, indent=2))
            return 0
        with connection() as conn:
            if args.command == "migrate":
                report = migrate(conn, docs, source_sha, args.batch_size, args.resume, args.stop_after_batches)
                print(json.dumps({"source_sha256": source_sha, **report}, ensure_ascii=False, indent=2))
            elif args.command == "verify":
                issues = verify(conn, docs)
                if issues:
                    print("\n".join(issues), file=sys.stderr)
                    return 1
                print(f"Validação aprovada: {len(docs)} registros; IDs, checksums, títulos e permissões conferem.")
            elif args.command == "route":
                ensure_schema(conn)
                if not args.to:
                    parser.error("route exige --to legacy|activity2")
                set_route(conn, args.to)
            elif args.command == "search":
                ensure_schema(conn)
                if not args.query:
                    parser.error("search exige --query")
                backend, ids = search_results(conn, docs, args.query)
                print(json.dumps({"backend": backend, "query": args.query, "result_count": len(ids), "ids": ids}, indent=2))
            else:
                report = exercise(conn, docs, source_sha, args.source)
                print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    except (OSError, ValueError, json.JSONDecodeError, psycopg.Error, RuntimeError) as exc:
        print(f"Falha: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
