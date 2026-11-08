#!/usr/bin/env python3
"""Orquestrador comparativo da Prova de Conceito (PoC) — Lab 6 (Tarefas 1 e 2).

Executa o benchmark lado a lado entre:
  - Tecnologia A: PostgreSQL 16 + pgvector (GIN tsvector + HNSW vector_cosine_ops)
  - Tecnologia B: Elasticsearch 8.15.0 (Lucene BM25 + HNSW dense_vector cosine)

Coleta métricas reais de indexação (75 documentos), latência de consultas (texto completo,
filtros combinados, busca semântica vetorial e busca híbrida RRF), consumo de memória RAM
dos contêineres Docker e concordância de resultados, salvando o relatório consolidado em
`results/poc_benchmark_results.json`.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from poc_elasticsearch import execute_elasticsearch_poc
from poc_pgvector import execute_pgvector_poc

BASE_DIR = Path(__file__).resolve().parent
RESULTS_DIR = BASE_DIR / "results"


def get_docker_container_stats() -> dict[str, dict[str, str]]:
    """Coleta consumo real de RAM e CPU dos contêineres da PoC via `docker stats --no-stream`."""
    stats: dict[str, dict[str, str]] = {}
    try:
        proc = subprocess.run(
            [
                "docker",
                "stats",
                "--no-stream",
                "--format",
                "{{.Name}}|{{.MemUsage}}|{{.MemPerc}}|{{.CPUPerc}}",
                "paperless-search-pgvector-poc",
                "paperless-search-es-poc",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        for line in proc.stdout.strip().splitlines():
            parts = line.split("|")
            if len(parts) == 4:
                name, mem_usage, mem_perc, cpu_perc = parts
                stats[name.strip()] = {
                    "mem_usage": mem_usage.strip(),
                    "mem_perc": mem_perc.strip(),
                    "cpu_perc": cpu_perc.strip(),
                }
    except Exception as exc:
        stats["error"] = {"message": str(exc)}
    return stats


def build_comparison_summary(pg_rep: dict[str, Any], es_rep: dict[str, Any]) -> list[dict[str, Any]]:
    """Compara cada uma das 11 consultas de benchmark entre PostgreSQL + pgvector e Elasticsearch."""
    comparisons: list[dict[str, Any]] = []
    sections = [
        ("full_text_search", "Texto Completo (FTS)"),
        ("filtered_search", "Filtros Combinados + RBAC"),
        ("semantic_vector_search", "Busca Semântica Vetorial (HNSW)"),
        ("hybrid_rrf_search", "Busca Híbrida (RRF: FTS + Vetorial + Filtro)"),
    ]
    for sec_key, sec_label in sections:
        pg_list = pg_rep[sec_key]
        es_list = es_rep[sec_key]
        for pg_q, es_q in zip(pg_list, es_list):
            pg_ids = [h["id"] for h in pg_q["top_hits"]]
            es_ids = [h["id"] for h in es_q["top_hits"]]
            overlap = len(set(pg_ids) & set(es_ids))
            comparisons.append(
                {
                    "query_id": pg_q["id"],
                    "category_type": sec_label,
                    "query": pg_q["query"],
                    "pg_latency_ms": pg_q["latency_ms"],
                    "es_latency_ms": es_q["latency_ms"],
                    "pg_top3_ids": pg_ids,
                    "es_top3_ids": es_ids,
                    "top1_same_doc": bool(pg_ids and es_ids and pg_ids[0] == es_ids[0]),
                    "top3_overlap_count": overlap,
                }
            )
    return comparisons


def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    print("=" * 88)
    print(" PoC Lab 6 — Database-per-Service com Busca Semântica (75 Documentos Paperless-ngx)")
    print("=" * 88)

    print("\n[1/3] Executando PoC na Tecnologia A: PostgreSQL 16 + pgvector...")
    pg_report = execute_pgvector_poc()

    print("[2/3] Executando PoC na Tecnologia B: Elasticsearch 8.15.0...")
    es_report = execute_elasticsearch_poc()

    print("[3/3] Coletando métricas de recursos dos contêineres Docker e consolidando resultados...")
    container_stats = get_docker_container_stats()
    query_comparisons = build_comparison_summary(pg_report, es_report)

    consolidated = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_size": 75,
        "embedding_dimensions": 64,
        "container_resources": container_stats,
        "postgresql_pgvector": pg_report,
        "elasticsearch": es_report,
        "head_to_head_queries": query_comparisons,
    }

    out_file = RESULTS_DIR / "poc_benchmark_results.json"
    out_file.write_text(json.dumps(consolidated, ensure_ascii=False, indent=2), encoding="utf-8")

    pg_sum = pg_report["summary"]
    es_sum = es_report["summary"]
    pg_mem = container_stats.get("paperless-search-pgvector-poc", {}).get("mem_usage", "N/A")
    es_mem = container_stats.get("paperless-search-es-poc", {}).get("mem_usage", "N/A")

    print("\n--- RESUMO EMPÍRICO DA PROVA DE CONCEITO ---")
    print(f"• Documentos Indexados         : {pg_sum['documents_indexed']} (PG) vs. {es_sum['documents_indexed']} (ES)")
    print(f"• Tempo de Criação de Schema   : {pg_sum['schema_creation_ms']} ms (PG) vs. {es_sum['schema_creation_ms']} ms (ES)")
    print(f"• Tempo Total de Indexação     : {pg_sum['indexing_total_ms']} ms (PG) vs. {es_sum['indexing_total_ms']} ms (ES)")
    print(f"• Latência Média de Consulta   : {pg_sum['avg_query_latency_ms']} ms (PG) vs. {es_sum['avg_query_latency_ms']} ms (ES)")
    print(f"• Tamanho em Disco (Índice+Dados): {pg_sum['total_size_pretty']} (PG) vs. {es_sum['total_size_pretty']} (ES)")
    print(f"• Consumo de Memória RAM Docker: {pg_mem} (PG) vs. {es_mem} (ES)")
    print("\n--- COMPARAÇÃO POR CONSULTA (TOP-3 IDs & LATÊNCIA) ---")
    for cmp_item in query_comparisons:
        print(
            f"  [{cmp_item['query_id']}] {cmp_item['category_type']:<44} | "
            f"PG: {cmp_item['pg_latency_ms']:>5.2f} ms (Top3={cmp_item['pg_top3_ids']}) | "
            f"ES: {cmp_item['es_latency_ms']:>5.2f} ms (Top3={cmp_item['es_top3_ids']}) | "
            f"Overlap={cmp_item['top3_overlap_count']}/3"
        )

    print(f"\n[OK] Relatório completo salvo em: {out_file}")


if __name__ == "__main__":
    main()
