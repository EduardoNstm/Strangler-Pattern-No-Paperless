"""Run with `uv run --locked python -m benchmarks --help` (Docker required)."""

import argparse
import asyncio
import hashlib
import os
import signal
import ssl
import sys
import traceback
from contextlib import aclosing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from benchmarks.config import BenchmarkError, Config
from benchmarks.corpus import corpus_digest, generate_corpus
from benchmarks.environment import ROOT, DisposableEnvironment
from benchmarks.results import compare_baseline, export_report
from benchmarks.runner import Runner, threshold_failures, wait_ready
from search_service.infrastructure.opensearch.schema import index_definition, validate_index


def parse_args(argv: list[str] | None = None) -> Config:
    parser = argparse.ArgumentParser(
        description="Benchmark an owned disposable SEARCH deployment; external URLs are rejected.",
        epilog="Requires locked dev dependencies, Docker and opensearchproject/opensearch:3.2.0. "
        "Options also support BENCHMARK_<UPPERCASE_OPTION>. Units: ms, seconds, requests/s.",
    )
    defaults = Config()
    for name, kind, help_text in (
        ("profile", str, "small=100, medium=1000, large=10000 (explicit, >=8 GiB Docker memory)"),
        ("documents", int, "override corpus size (10..10000; >1000 requires large)"),
        ("seed", int, "synthetic content seed"),
        ("write_clients", int, "concurrent writers for initial upsert/update/delete and cleanup"),
        ("mutation_documents", int, "number of corpus documents to update and delete"),
        ("requests", int, "maximum measured requests per query scenario and concurrency"),
        ("duration_seconds", float, "maximum query dispatch duration per scenario"),
        ("timeout_seconds", float, "per-request deadline, including response body"),
        ("readiness_seconds", float, "startup deadline per component"),
        ("visibility_seconds", float, "corpus visibility polling deadline"),
        ("warmup_requests", int, "unmeasured sequential queries per scenario and concurrency"),
        ("requests_per_second", float, "optional aggregate query rate cap per scenario"),
        ("output", Path, "parent directory for run-specific JSON/CSV exports"),
        ("baseline", Path, "independently produced v1 JSON export to compare"),
        ("embedding_model_path", Path, "pinned ONNX model directory for semantic/hybrid workloads"),
        ("environment_class", str, "nonpersonal hardware/environment class label"),
        ("backend_memory_mb", int, "disposable backend memory limit in MiB"),
        ("backend_cpus", float, "disposable backend CPU limit"),
        ("max_p95_ms", float, "optional search-only p95 threshold"),
        ("max_p99_ms", float, "optional search-only p99 threshold"),
        ("min_successful_per_second", float, "optional search-only throughput threshold"),
    ):
        parser.add_argument(
            "--" + name.replace("_", "-"),
            type=kind,
            default=os.environ.get("BENCHMARK_" + name.upper(), getattr(defaults, name)),
            help=help_text,
        )
    parser.add_argument(
        "--clients",
        default=os.environ.get("BENCHMARK_CLIENTS", "1"),
        help="comma-separated query concurrency levels, e.g. 1,5,10,25",
    )
    parser.add_argument(
        "--scenarios",
        default=os.environ.get("BENCHMARK_SCENARIOS", ",".join(defaults.scenarios)),
        help="comma-separated query scenarios; default: all 12",
    )
    parser.add_argument(
        "--strategies",
        default=os.environ.get("BENCHMARK_STRATEGIES", "lexical"),
        help="comma-separated lexical,semantic,hybrid strategies",
    )
    values = vars(parser.parse_args(argv))
    try:
        values["clients"] = tuple(int(value) for value in values["clients"].split(","))
        values["scenarios"] = tuple(values["scenarios"].split(","))
        values["strategies"] = tuple(values["strategies"].split(","))
        return Config.model_validate(values)
    except ValueError, ValidationError:
        parser.error(
            "Invalid benchmark configuration. Check bounds, profiles and selected scenarios."
        )


async def prepare_backend(env: DisposableEnvironment) -> httpx.AsyncClient:
    try:
        async with asyncio.timeout(env.config.readiness_seconds):
            for _ in range(int(env.config.readiness_seconds / 0.1) + 1):
                if await asyncio.to_thread(env.ca.is_file):
                    break
                await asyncio.sleep(0.1)
            else:
                raise BenchmarkError("Disposable backend did not produce its test CA.")
            context = await asyncio.to_thread(ssl.create_default_context, cafile=str(env.ca))
            client = httpx.AsyncClient(
                base_url=env.backend_url,
                verify=context,
                auth=("admin", env.backend_password),
                trust_env=False,
                follow_redirects=False,
                timeout=env.config.timeout_seconds,
            )
            try:
                for _ in range(int(env.config.readiness_seconds / 0.2) + 1):
                    try:
                        response = await client.get("/_cluster/health")
                        if response.status_code in {401, 403}:
                            raise BenchmarkError("Disposable backend authentication failed.")
                        if response.status_code == 200:
                            body = response.json()
                            if body.get("status") in {"green", "yellow"}:
                                info = await client.get("/")
                                info.raise_for_status()
                                env.metadata["backend_version"] = info.json()["version"]["number"]
                                return client
                    except httpx.ConnectError, httpx.TimeoutException:
                        pass
                    await asyncio.sleep(0.2)
            except BaseException:
                await client.aclose()
                raise
            await client.aclose()
    except TimeoutError:
        pass
    raise BenchmarkError("Disposable backend readiness deadline exceeded.")


async def run_deployment(env: DisposableEnvironment, report: dict[str, Any]) -> None:
    report["phase"] = "backend_readiness"
    backend = await prepare_backend(env)
    async with aclosing(backend):
        report["phase"] = "search_readiness"
        env.start_service()
        async with httpx.AsyncClient(
            base_url=env.url,
            headers={"Authorization": f"Bearer {env.token}"},
            timeout=env.config.timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=max(*env.config.clients, env.config.write_clients)),
        ) as client:
            await wait_ready(client, env.config.readiness_seconds)
            if env.process is None or env.process.poll() is not None:
                raise BenchmarkError("Owned SEARCH process failed to start.")
            metadata = await backend.get(f"/{env.index}")
            metadata.raise_for_status()
            validate_index(metadata.json()[env.index], f"{env.index}-active")
            count = await backend.get(f"/{env.index}/_count")
            count.raise_for_status()
            if count.json().get("count") != 0:
                raise BenchmarkError("Disposable benchmark index must be empty before preparation.")
            report["environment"] = env.metadata
            report["environment"]["index_configuration"] = index_definition(f"{env.index}-active")[
                "settings"
            ]
            report["comparison_context"].update(
                {
                    "host_os": env.metadata["os"],
                    "logical_cpus": env.metadata["logical_cpus"],
                    "docker_cpus": env.metadata["docker_cpus"],
                    "docker_memory_bytes": env.metadata["docker_memory_bytes"],
                }
            )
            stopped = asyncio.Event()

            async def sample_resources() -> None:
                # Bounded snapshots through Docker, outside HTTP latency measurements.
                for _ in range(360):
                    report["resource_samples"].append(await asyncio.to_thread(env.snapshot, "load"))
                    try:
                        await asyncio.wait_for(stopped.wait(), timeout=10)
                        break
                    except TimeoutError:
                        pass

            sampler = asyncio.create_task(sample_resources())
            try:
                report["phase"] = "measurement"
                runner = Runner(
                    env.config,
                    client,
                    url=env.url,
                    token=env.token,
                    run_id=env.run_id,
                    index=env.index,
                    owned=True,
                    report=report,
                )
                await runner.run()
            finally:
                stopped.set()
                await sampler


def initial_report(config: Config, run_id: str) -> dict[str, Any]:
    source = hashlib.sha256()
    for path in sorted((ROOT / "src").rglob("*.py")):
        source.update(path.relative_to(ROOT).as_posix().encode())
        source.update(path.read_bytes())
    return {
        "schema_version": 1,
        "origin": "SEARCH",
        "run_id": run_id,
        "started_at": datetime.now(UTC).isoformat(),
        "status": "starting",
        "config": config.model_dump(mode="json", exclude={"output", "baseline"}),
        "source_sha256": source.hexdigest(),
        "comparison_context": {
            "environment_class": config.environment_class,
            "corpus_size": config.corpus_size,
            "corpus_sha256": corpus_digest(generate_corpus(config.corpus_size, config.seed)),
            "seed": config.seed,
            "scenarios": list(config.scenarios),
            "strategies": list(config.strategies),
            "clients": list(config.clients),
            "write_clients": config.write_clients,
            "mutation_documents": min(config.mutation_documents, config.corpus_size),
            "requests": config.requests,
            "duration_seconds": config.duration_seconds,
            "warmup_requests": config.warmup_requests,
            "timeout_seconds": config.timeout_seconds,
            "requests_per_second": config.requests_per_second,
            "backend_memory_mb": config.backend_memory_mb,
            "backend_cpus": config.backend_cpus,
            "query_policy": "scoped, document_id asc, native highlights, OR text, v1 corpus",
        },
        "measurement_policy": {
            "clock": "perf_counter monotonic high resolution",
            "latency": "HTTP dispatch through complete response body; excludes validation",
            "latency_population": "all measured requests, including failures",
            "percentile": "linear interpolation at (n-1)*p/100",
            "throughput": "completed or valid responses divided by measured wall seconds",
            "dispatch": "bounded closed-loop workers; optional aggregate rate cap; drain in-flight",
            "warmup": "sequential per scenario/concurrency, discarded from measured samples",
            "resource_sampling": "Docker snapshots about every 10s, max 360; not peak measurements",
            "threshold_scope": "search operations only; none enforced unless explicitly configured",
            "write_visibility": "HTTP waits for refresh; scoped polling independently verifies",
        },
        "loaded_corpus_size": 0,
        "results": [],
        "resource_samples": [],
        "cleanup": {},
        "limitations": [
            "Local synthetic corpus; this is not a production-scale capacity claim.",
            "p95/p99 from fewer than 100 samples are marked limited_samples.",
            "Client, SEARCH and Docker may share host resources; no cold start is measured.",
            "Service CPU/RSS is unavailable; backend snapshots do not measure peaks.",
            "Native highlights are always enabled; no unsupported title-only or toggle is used.",
            "Visibility timings include polling/validation overhead; refresh is not timed per ID.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    config = parse_args(argv)
    env = DisposableEnvironment(config)
    report = initial_report(config, env.run_id)
    code = 1
    print(
        f"Starting isolated benchmark {env.run_id}: {config.corpus_size} documents; "
        f"query clients={config.clients}; write clients={config.write_clients}",
        flush=True,
    )
    try:
        report["phase"] = "deployment_start"
        env.start()
        asyncio.run(run_deployment(env, report))
        report["threshold_failures"] = threshold_failures(report, config)
        if config.baseline is not None:
            report["baseline"] = compare_baseline(report, config.baseline)
        report["status"] = "threshold_failed" if report["threshold_failures"] else "completed"
        code = 3 if report["threshold_failures"] else 0
    except KeyboardInterrupt:
        report["status"] = "interrupted"
        code = 130
    except BenchmarkError as error:
        report.update(status="failed", error=str(error))
    except Exception as error:
        # Library errors can include URLs/headers/payloads: do not expose their strings.
        report.update(status="failed", error="Benchmark execution or configuration failed.")
        report["error_type"] = type(error).__name__
        report["error_frames"] = [
            {"file": Path(frame.filename).name, "function": frame.name, "line": frame.lineno}
            for frame in traceback.extract_tb(error.__traceback__)[-8:]
        ]
    finally:
        try:
            env.close()
        except BenchmarkError as error:
            report["cleanup"]["error"] = str(error)
            report["status"] = "failed"
            code = 1
        report["cleanup"].update(env.cleanup_status)
        report["finished_at"] = datetime.now(UTC).isoformat()
        output = config.output.resolve() / env.run_id
        json_path, csv_path = export_report(report, output)
        print(f"Status: {report['status']}; JSON: {json_path}; CSV: {csv_path}", flush=True)
        if report.get("error"):
            print(report["error"], file=sys.stderr)
    return code


def terminate(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    raise SystemExit(main())
