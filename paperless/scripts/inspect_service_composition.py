"""Resume and inspect only the runner's private, disposable compositions."""

# ruff: noqa: INP001, T201
import argparse
import json
import os
import re
import secrets
import subprocess
from pathlib import Path

import check_search_compose as checks
import test_service_composition as composition
from dotenv import dotenv_values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--latest", action="store_true")
    parser.add_argument("--tls-env-file", type=Path)
    parser.add_argument("--backend-probe", action="store_true")
    parser.add_argument("--write-probe", action="store_true")
    parser.add_argument("--seed-probe", action="store_true")
    parser.add_argument("--start", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--services", nargs="*", default=[])
    args = parser.parse_args()
    path = args.env_file
    if args.latest:
        path = next(
            (
                candidate
                for candidate in sorted(
                    (checks.ROOT / "tmp/.private-composition").glob("*.env"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if re.fullmatch(
                    r"composition-[a-f0-9]{20}-search:git-[a-f0-9]{40}",
                    dotenv_values(candidate).get("SEARCH_SERVICE_IMAGE", ""),
                )
            ),
            None,
        )
    if path is None:
        parser.error("Select a private runner environment.")
    values = dict(dotenv_values(path))
    if args.tls_env_file:
        values.update(
            {
                key: value
                for key, value in dotenv_values(args.tls_env_file).items()
                if key
                in {
                    "OPENSEARCH_CONFIG_DIR",
                    "OPENSEARCH_IMAGE",
                    "SEARCH_OPENSEARCH_USERNAME",
                    "SEARCH_OPENSEARCH_PASSWORD",
                }
            },
        )
    project = values.get("PAPERLESS_OCR_POC_PROJECT_NAME", "")
    if not re.fullmatch(r"composition-[a-f0-9]{20}", project):
        parser.error("Only private runner projects may be inspected.")
    allowed = {
        "paperless",
        "broker",
        "db",
        "ocr-mock",
        "search-service",
        "search-backend",
        "otel-collector",
        "jaeger",
        "prometheus",
        "grafana",
    }
    if not set(args.services).issubset(allowed):
        parser.error("Unknown service selection.")
    env = {**os.environ, **{k: v for k, v in values.items() if v is not None}}
    env.setdefault("GRAFANA_ADMIN_PASSWORD", secrets.token_hex(32))
    env.setdefault("GRAFANA_PORT", "0")
    compose = checks.compose_arguments(
        [path],
        prebuilt=True,
        observability=bool(values.get("PAPERLESS_METRICS_TOKEN")),
        tls=bool(
            args.tls_env_file or values.get("PAPERLESS_COMPOSITION_TLS") == "true",
        ),
    )
    compose[2:2] = ["-p", project]

    def run(command):
        return subprocess.run(
            command,
            cwd=checks.ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    if args.start:
        result = run([*compose, "up", "-d", "--no-build", *args.services])
        if result.returncode:
            required = re.search(r"required variable ([A-Z_]+)", result.stderr)
            print("START_FAILED" + (":" + required[1] if required else ""))
    result = run([*compose, "ps", "--all", "--format", "json"])
    try:
        records = json.loads(result.stdout)
        if isinstance(records, dict):
            records = [records]
    except ValueError:
        records = [
            json.loads(line)
            for line in result.stdout.splitlines()
            if line.startswith("{")
        ]
    for item in records:
        log = run(["docker", "logs", "--tail", "80", item["ID"]])
        text = (log.stdout + log.stderr).lower()
        categories = [
            label
            for label in (
                "permission denied",
                "invalid configuration",
                "error decoding",
                "address already in use",
                "unable to open",
                "failed to create",
                "failed to load ssl configuration",
                "not initialized",
                "cannot read",
                "certificate",
                "bootstrap checks failed",
                "demo certificates",
                "index_incompatible",
                "initialization_unavailable",
            )
            if label in text
        ]
        paths = [
            label
            for label in (
                "/var/lib/otel",
                "/badger",
                "/var/lib/grafana",
                "/prometheus",
                "/run/secrets",
            )
            if label in text
        ]
        print(
            json.dumps(
                {
                    "service": item["Service"],
                    "state": item["State"],
                    "health": item.get("Health"),
                    "categories": categories,
                    "paths": paths,
                },
            ),
        )
    if args.stop:
        run([*compose, "down"])
    if args.backend_probe:
        source = r"""
import asyncio,logging,json,re
logging.disable(logging.CRITICAL)
from search_service.config import Settings
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.store import OpenSearchStore
async def main():
    settings=Settings()
    client=create_client(settings)
    store=OpenSearchStore(client,settings)
    async def pit_roundtrip():
        pit=await client.create_pit(index=store.index,params={'keep_alive':'1m'})
        try:
            await client.search(body={'pit':{'id':pit['pit_id'],'keep_alive':'1m'},'size':0,'query':{'match_all':{}}})
        finally:
            await client.delete_pit(body={'pit_id':[pit['pit_id']]})
    async def scroll_roundtrip():
        page=await client.search(index=store.index,body={'query':{'match_all':{}},'size':1},scroll='1m')
        try:
            await client.scroll(body={'scroll_id':page['_scroll_id'],'scroll':'1m'})
        finally:
            await client.clear_scroll(body={'scroll_id':[page['_scroll_id']]})
    try:
        operations=[('initialize',store.initialize),('readiness',store.is_ready),('health',client.cluster.health),('state',lambda:client.cluster.state(metric='blocks',index=settings.opensearch_index)),('missing_document',lambda:client.get(index=store.index,id=str(2**63-1))),('analyze',lambda:client.indices.analyze(body={'tokenizer':'keyword','filter':['lowercase'],'text':'probe'})),('pit',pit_roundtrip)]
        if __import__('sys').argv[-1] == 'write':
            operations.append(('write_tombstone',lambda:client.index(index=store.index,id=str(2**63-2),body={'document_id':2**63-2,'source_version':1,'deleted':True},refresh='wait_for')))
        operations.append(('scroll',scroll_roundtrip))
        for operation,execute in operations:
            try:
                result=await execute()
                print('BACKEND_PROBE='+json.dumps({'operation':operation,'success':result is not False}))
            except Exception as error:
                chain=[]
                current=error
                for _ in range(6):
                    if not isinstance(current,BaseException): break
                    missing=re.search(r'no permissions for \[((?:indices|cluster):[A-Za-z0-9_:/.*-]+)\]',str(getattr(current,'info','')))
                    chain.append({'type':type(current).__name__,'missing_action':missing[1] if missing else None,'verify_code':getattr(current,'verify_code',None) if isinstance(getattr(current,'verify_code',None),int) else None,'errno':getattr(current,'errno',None) if isinstance(getattr(current,'errno',None),int) else None})
                    current=next((value for value in [getattr(current,'certificate_error',None),getattr(current,'os_error',None),getattr(current,'info',None),current.__cause__,current.__context__] if isinstance(value,BaseException) and value is not current),None)
                print('BACKEND_PROBE='+json.dumps({'operation':operation,'error_type':type(error).__name__,'status':getattr(error,'status_code',None) if isinstance(getattr(error,'status_code',None),int) else None,'causes':chain}))
    finally: await client.close()
asyncio.run(main())
"""
        result = run(
            [
                *compose,
                "run",
                "--rm",
                "--no-deps",
                "--entrypoint",
                "python",
                "search-service",
                "-c",
                source,
                "write" if args.write_probe else "read",
            ],
        )
        for line in result.stdout.splitlines():
            if line.startswith("BACKEND_PROBE="):
                print(line)
    if args.seed_probe:
        try:
            composition.probe(compose, env, "tesseract", "seed")
            print("SEED_PROBE=success")
        except composition.TestFailure as error:
            print("SEED_PROBE=" + str(error))


if __name__ == "__main__":
    main()
