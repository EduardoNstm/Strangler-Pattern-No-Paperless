"""The benchmark's mock tests need neither Docker nor OpenSearch."""

import asyncio
import csv
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from pydantic import ValidationError

from benchmarks.__main__ import initial_report, main, parse_args, run_deployment
from benchmarks.config import BenchmarkError, Config, validate_target
from benchmarks.corpus import corpus_digest, generate_corpus, scenario, search_scenarios
from benchmarks.environment import OWNER_LABEL, DisposableEnvironment
from benchmarks.results import Sample, compare_baseline, export_report, percentile, summarize
from benchmarks.runner import ContractError, Runner, validate_search, wait_ready
from search_service.application.projections import payload_checksum
from search_service.contracts import IndexDocumentRequest

RUN_ID = "a" * 32
TOKEN = "benchmark-unit-test-credential-0000000000"
URL = "http://127.0.0.1:18000"


def make_runner(config: Config, client: httpx.AsyncClient) -> Runner:
    return Runner(
        config,
        client,
        url=URL,
        token=TOKEN,
        run_id=RUN_ID,
        index=f"bench-search-{RUN_ID}",
        owned=True,
        report=initial_report(config, RUN_ID),
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "accepted"},
        {"source_version": 2},
        {"document_id": 123},
        {"payload_checksum": "a" * 64},
        {"index_generation": "replacement-generation"},
    ],
)
def test_benchmark_rejects_ambiguous_or_mismatched_confirmations(changes: dict[str, Any]) -> None:
    async def exercise() -> None:
        async with httpx.AsyncClient() as client:
            runner = make_runner(Config(documents=10), client)
            document = runner.documents[0]
            runner.index_generation = "benchmark-generation"
            receipt = {
                "document_id": document.document_id,
                "source_version": 1,
                "status": "completed",
                "payload_checksum": payload_checksum(
                    document.document_id, IndexDocumentRequest.model_validate(document.payload)
                ),
                "index_generation": "benchmark-generation",
            }
            with pytest.raises(ContractError):
                runner.validate_put(httpx.Response(200, json={**receipt, **changes}), document, 1)

    asyncio.run(exercise())


class SyntheticService:
    def __init__(self) -> None:
        self.active: dict[int, dict[str, Any]] = {}
        self.versions: dict[int, int] = {}
        self.writes: list[tuple[str, int, int]] = []
        self.searches = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.url.path == "/health/ready":
            return httpx.Response(200, json={"status": "READY", "service": "search-service"})
        if request.url.path == "/internal/v1/capabilities":
            return httpx.Response(
                200,
                json={
                    "contract_version": "1.0",
                    "schema_version": 1,
                    "index_generation": "benchmark-generation",
                    "checksum_algorithm": "sha256-canonical-json-v1",
                    "capabilities": {
                        "synchronous_indexing": True,
                        "persistent_tombstones": True,
                        "monotonic_source_versions": True,
                        "idempotent_replay": True,
                        "payload_checksum": True,
                        "authorization_before_pagination": True,
                    },
                },
            )
        if request.method in {"PUT", "DELETE"}:
            document_id = int(request.url.path.rsplit("/", 1)[1])
            payload = json.loads(request.content) if request.method == "PUT" else {}
            version = payload.get(
                "source_version", int(request.url.params.get("source_version", 0))
            )
            assert version >= self.versions.get(document_id, 0)
            if version == self.versions.get(document_id, 0):
                assert payload == self.active[document_id]
            self.versions[document_id] = version
            self.writes.append((request.method, document_id, version))
            if request.method == "DELETE":
                self.active.pop(document_id, None)
                return httpx.Response(204)
            self.active[document_id] = payload
            return httpx.Response(
                200,
                json={
                    "document_id": document_id,
                    "source_version": version,
                    "status": "completed",
                    "payload_checksum": payload_checksum(
                        document_id, IndexDocumentRequest.model_validate(payload)
                    ),
                    "index_generation": "benchmark-generation",
                },
            )
        self.searches += 1
        body = json.loads(request.content)
        filters = body["filters"]
        ids = []
        for document_id, doc in sorted(self.active.items()):
            if document_id not in body["authorization_scope"]["allowed_document_ids"]:
                continue
            words = (doc["title"] + " " + doc["content"]).split()
            if not any(term in words for term in body["query"].split()):
                continue
            if any(
                filters[field] and doc[target] not in filters[field]
                for field, target in (
                    ("document_type_ids", "document_type_id"),
                    ("correspondent_ids", "correspondent_id"),
                )
            ):
                continue
            if not set(filters["tag_ids"]) <= set(doc["tag_ids"]):
                continue
            if filters["created_at_from"] and doc["created_at"] < filters["created_at_from"]:
                continue
            if filters["created_at_to"] and doc["created_at"] > filters["created_at_to"]:
                continue
            ids.append(document_id)
        page = body["pagination"]["page"]
        size = body["pagination"]["page_size"]
        hits = []
        for document_id in ids[(page - 1) * size : page * size]:
            text = self.active[document_id]["content"][:100]
            hits.append(
                {
                    "document_id": document_id,
                    "score": 1.0,
                    "snippet": text,
                    "highlights": [
                        {"field": "content", "fragment": text, "spans": [{"start": 0, "end": 11}]}
                    ],
                }
            )
        return httpx.Response(
            200,
            json={
                "results": hits,
                "pagination": {"page": page, "page_size": size, "total": len(ids)},
            },
        )


def test_percentiles_counts_throughput_and_units() -> None:
    values = [40.0, 10.0, 30.0, 20.0]
    assert percentile(values, 50) == 25
    assert percentile(values, 95) == pytest.approx(38.5)
    assert percentile(values, 99) == pytest.approx(39.7)
    assert percentile([], 99) is None
    assert percentile([7.0], 99) == 7
    assert percentile(values, 0) == 10
    assert percentile(values, 100) == 40
    with pytest.raises(ValueError):
        percentile(values, 101)
    row = summarize(
        "common",
        "search",
        [
            Sample(10, 200),
            Sample(20, 503, "http"),
            Sample(30, 200, "contract"),
            Sample(40, None, "timeout"),
        ],
        2,
        100,
        5,
    )
    assert row["requests"] == 4
    assert row["successes"] == 1
    assert row["failures"] == 3
    assert row["http_errors"] == 1
    assert row["contract_errors"] == row["timeouts"] == 1
    assert row["error_rate"] == 0.75
    assert row["http_error_rate"] == 0.25
    assert row["completed_per_second"] == 2
    assert row["successful_per_second"] == 0.5
    assert row["mean_ms"] == row["p50_ms"] == 25
    assert row["limited_samples"] is True
    with pytest.raises(ValueError):
        summarize("common", "search", [], 0, 100, 1)


def test_seeded_corpus_and_query_expectations() -> None:
    docs = generate_corpus(100, 42)
    assert docs == generate_corpus(100, 42)
    assert corpus_digest(docs) == corpus_digest(generate_corpus(100, 42, base_id=1000))
    assert corpus_digest(docs) != corpus_digest(generate_corpus(100, 43))
    assert len({len(doc.payload["content"]) for doc in docs}) > 3
    cases = {case.name: case for case in search_scenarios(docs)}
    assert len(cases) == 12
    assert cases["rare"].expected_ids == (1, 51)
    assert cases["absent"].expected_ids == ()
    assert cases["filters"].expected_ids == tuple(range(2, 101, 12))
    assert cases["dates"].expected_ids == tuple(range(11, 22))
    assert cases["page_deep"].request.pagination.page == 10
    assert cases["authorized_scope"].expected_ids == tuple(range(1, 101, 2))


@pytest.mark.parametrize(
    "changes",
    [
        {"clients": ()},
        {"clients": (0,)},
        {"clients": (26,)},
        {"clients": (1, 1)},
        {"duration_seconds": 0},
        {"timeout_seconds": float("nan")},
        {"requests": 0},
        {"documents": 10_000},
        {"scenarios": ("unsupported",)},
        {"scenarios": ()},
        {"baseline": Path("missing-baseline.json")},
        {"environment_class": "personal@example.org"},
    ],
)
def test_invalid_configuration(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Config.model_validate(changes)


def test_profiles_environment_and_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Config().corpus_size == 100
    assert Config(profile="medium").corpus_size == 1000
    assert Config(profile="large").corpus_size == 10_000
    monkeypatch.setenv("BENCHMARK_CLIENTS", "1,5")
    monkeypatch.setenv("BENCHMARK_REQUESTS", "12")
    config = parse_args(["--profile", "medium", "--scenarios", "common,filters"])
    assert config.clients == (1, 5) and config.requests == 12
    assert config.scenarios == ("common", "filters")
    with pytest.raises(SystemExit) as error:
        parse_args(["--clients", "bad"])
    assert error.value.code == 2


@pytest.mark.parametrize(
    "url,owned,index,token",
    [
        ("https://production.example.org", True, f"bench-search-{RUN_ID}", TOKEN),
        (URL, False, f"bench-search-{RUN_ID}", TOKEN),
        (URL, True, "shared-documents", TOKEN),
        (URL, True, f"bench-search-{RUN_ID}", ""),
        ("http://user:secret@127.0.0.1:8000", True, f"bench-search-{RUN_ID}", TOKEN),
        (URL + "/redirect", True, f"bench-search-{RUN_ID}", TOKEN),
    ],
)
def test_reject_unisolated_target_or_missing_credential(
    url: str,
    owned: bool,
    index: str,
    token: str,
) -> None:
    with pytest.raises(BenchmarkError):
        validate_target(url, token, owned=owned, index=index, run_id=RUN_ID)


@pytest.mark.parametrize(
    "status,content,expected",
    [
        (200, b"not-json", "contract"),
        (200, b"{}", "contract"),
        (503, b"{}", "http"),
        (401, b"{}", "authentication"),
        (403, b"{}", "authentication"),
        (202, b"{}", "http"),
    ],
)
def test_http_and_contract_failures(status: int, content: bytes, expected: str) -> None:
    async def run() -> None:
        async with httpx.AsyncClient() as client:
            runner = make_runner(Config(documents=10), client)
            case = search_scenarios(runner.documents)[0]

            async def operation() -> httpx.Response:
                return httpx.Response(status, content=content)

            sample = await runner.sample(
                operation, lambda response: validate_search(response, case), 200
            )
            assert sample.error == expected

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["duplicate", "unauthorized", "pagination", "total", "highlights"])
def test_invalid_search_semantics(kind: str) -> None:
    docs = generate_corpus(10, 42)
    case = scenario("check", docs, highlights=kind == "highlights")
    ids = list(range(1, 11))
    if kind == "duplicate":
        ids[-1] = ids[0]
    if kind == "unauthorized":
        ids[-1] = 999
    body = {
        "results": [{"document_id": doc_id} for doc_id in ids],
        "pagination": {
            "page": 2 if kind == "pagination" else 1,
            "page_size": 10,
            "total": 11 if kind == "total" else 10,
        },
    }
    with pytest.raises(ContractError):
        validate_search(httpx.Response(200, json=body), case)


def test_timeout_transport_unavailable_and_monotonic_conversion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run() -> None:
        async with httpx.AsyncClient() as client:
            runner = make_runner(Config(documents=10, timeout_seconds=0.001), client)

            async def slow() -> httpx.Response:
                await asyncio.sleep(0.1)
                return httpx.Response(204)

            sample = await runner.sample(slow, runner.validate_delete, 204)
            assert sample.error == "timeout" and sample.status is None

            async def unavailable() -> httpx.Response:
                raise httpx.ConnectError("must not appear in results")

            assert (
                await runner.sample(unavailable, runner.validate_delete, 204)
            ).error == "transport"

            async def ready() -> httpx.Response:
                return httpx.Response(204)

            times = iter([1.0, 1.012345])
            monkeypatch.setattr("benchmarks.runner.perf_counter", lambda: next(times))
            assert (
                await runner.sample(ready, runner.validate_delete, 204)
            ).latency_ms == pytest.approx(12.345)

        def no_service(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("unavailable")

        async with httpx.AsyncClient(
            base_url=URL, transport=httpx.MockTransport(no_service)
        ) as client:
            with pytest.raises(BenchmarkError, match="readiness"):
                await wait_ready(client, 0.01)

    asyncio.run(run())


def test_full_mock_workflow_warmup_exports_and_cleanup(tmp_path: Path) -> None:
    async def run() -> None:
        service = SyntheticService()
        async with httpx.AsyncClient(
            base_url=URL,
            transport=httpx.MockTransport(service),
            headers={"Authorization": f"Bearer {TOKEN}"},
        ) as client:
            config = Config(documents=10, clients=(1, 3), requests=4, warmup_requests=2)
            runner = make_runner(config, client)
            await runner.run()
            report = runner.report
            assert report["loaded_corpus_size"] == 10
            assert len(report["results"]) == 28
            searches = [row for row in report["results"] if row["operation"] == "search"]
            assert all(row["requests"] == row["successes"] == 4 for row in searches)
            assert service.searches > sum(row["requests"] for row in searches) + 48
            assert all(row["failures"] == 0 for row in report["results"])
            assert report["cleanup"]["documents_removed"] is True
            assert not service.active
            assert len(service.versions) == 11  # Ten measured documents and a capability probe.
            assert set(service.versions.values()) == {4}
            json_path, csv_path = export_report(report, tmp_path)
            text = json_path.read_text(encoding="utf-8")
            assert TOKEN not in text and "Authorization" not in text
            assert json.loads(text)["results"][0]["successes"] == 10
            with csv_path.open(newline="", encoding="utf-8") as stream:
                rows = list(csv.DictReader(stream))
            assert len(rows) == 28 and rows[0]["successes"] == "10"

    asyncio.run(run())


def test_cleanup_only_attempted_ids_and_on_contract_failure() -> None:
    async def run() -> None:
        service = SyntheticService()
        unexpected_id = 123
        service.active[unexpected_id] = generate_corpus(1, 42)[0].payload
        async with httpx.AsyncClient(
            base_url=URL,
            transport=httpx.MockTransport(service),
            headers={"Authorization": f"Bearer {TOKEN}"},
        ) as client:
            runner = make_runner(Config(documents=10), client)
            with pytest.raises(BenchmarkError, match="not owned"):
                await runner.delete(unexpected_id)
            await runner.put(runner.documents[0])
            await runner.cleanup()
            assert list(service.active) == [unexpected_id]
            assert [entry[1] for entry in service.writes] == [runner.documents[0].document_id] * 2

            def malformed(request: httpx.Request) -> httpx.Response:
                if request.method == "PUT":
                    service(request)
                    return httpx.Response(200, json={"unexpected": True})
                return service(request)

            client._transport = httpx.MockTransport(malformed)
            other = make_runner(Config(documents=10), client)
            with pytest.raises(ContractError):
                await other.run()
            assert other.report["cleanup"]["documents_removed"] is True
            assert list(service.active) == [unexpected_id]

    asyncio.run(run())


def test_cleanup_refuses_foreign_container(monkeypatch: pytest.MonkeyPatch) -> None:
    env = DisposableEnvironment(Config())
    env.container_id = "container-id"
    calls = []

    def fake_docker(*arguments: str, timeout: float = 60) -> str:
        calls.append(arguments)
        return json.dumps(
            [
                {
                    "Id": env.container_id,
                    "Name": f"/{env.name}",
                    "Config": {"Labels": {OWNER_LABEL: "another-run"}},
                }
            ]
        )

    monkeypatch.setattr("benchmarks.environment.docker", fake_docker)
    with pytest.raises(BenchmarkError, match="cleanup"):
        env.close()
    assert all(call[0] != "rm" for call in calls)
    assert env.cleanup_status["deployment_removed"] is False


def test_cleanup_confirms_owned_container_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    env = DisposableEnvironment(Config())
    env.container_id = "owned-container-id"
    calls = []

    def fake_docker(*arguments: str, timeout: float = 60) -> str:
        calls.append(arguments)
        if arguments[0] == "inspect":
            return json.dumps(
                [
                    {
                        "Id": env.container_id,
                        "Name": f"/{env.name}",
                        "Config": {"Labels": {OWNER_LABEL: env.run_id}},
                    }
                ]
            )
        return ""

    monkeypatch.setattr("benchmarks.environment.docker", fake_docker)
    env.close()
    assert ("rm", "--force", "owned-container-id") in calls
    assert env.cleanup_status["container_removed"] is True
    assert env.cleanup_status["deployment_removed"] is True


def test_service_environment_does_not_inherit_credentials_or_proxies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tempfile

    monkeypatch.setenv("SEARCH_OPENSEARCH_INDEX", "production")
    monkeypatch.setenv("SEARCH_OPENSEARCH_PASSWORD", "must-not-be-inherited")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "must-not-be-inherited")
    monkeypatch.setenv("HTTPS_PROXY", "https://proxy.example.org")
    env = DisposableEnvironment(Config())
    env.state = tempfile.TemporaryDirectory(dir=tmp_path)
    env.url = URL
    env.backend_url = "https://127.0.0.1:19200"
    env._password = "generated-test-only-password"
    arguments: dict[str, Any] = {}

    def fake_process(*args: Any, **kwargs: Any) -> Any:
        arguments.update(kwargs)
        return MagicMock()

    monkeypatch.setattr("benchmarks.environment.subprocess.Popen", fake_process)
    try:
        env.start_service()
        actual = arguments["env"]
        assert actual["SEARCH_ENVIRONMENT"] == "test"
        assert actual["SEARCH_OPENSEARCH_INDEX"] == env.index
        assert actual["SEARCH_OPENSEARCH_PASSWORD"] == env.backend_password
        assert "OTEL_EXPORTER_OTLP_HEADERS" not in actual
        assert "HTTPS_PROXY" not in actual
        assert "must-not-be-inherited" not in json.dumps(actual)
        assert arguments["cwd"] == env.state.name
    finally:
        env.close()


def test_concurrency_request_and_rate_limits() -> None:
    async def run() -> None:
        async with httpx.AsyncClient() as client:
            runner = make_runner(Config(documents=10), client)
            active = peak = 0

            async def operation() -> httpx.Response:
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.002)
                active -= 1
                return httpx.Response(204)

            async def request(_: int) -> Sample:
                return await runner.sample(operation, runner.validate_delete, 204)

            row = await runner.measure("bounded", "delete", 5, 20, request)
            assert peak == 5 and row["requests"] == 20
            limited = make_runner(
                Config(documents=10, duration_seconds=0.025, requests_per_second=100), client
            )
            row = await limited.measure("rate_limited", "search", 5, 100, request, timed=True)
            assert 1 <= row["requests"] <= 3

    asyncio.run(run())


def test_visibility_polling_and_deadline() -> None:
    async def run() -> None:
        calls = 0

        def delayed(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            hits = [] if calls < 2 else [{"document_id": 1}]
            return httpx.Response(
                200,
                json={
                    "results": hits,
                    "pagination": {"page": 1, "page_size": 100, "total": len(hits)},
                },
            )

        async with httpx.AsyncClient(
            base_url=URL, transport=httpx.MockTransport(delayed)
        ) as client:
            runner = make_runner(Config(documents=10), client)
            case = scenario("visible", generate_corpus(1, 42))
            assert await runner.visible(case) >= 0
            assert calls == 2
            calls = 0
            runner = make_runner(Config(documents=10, visibility_seconds=0.001), client)
            with pytest.raises(BenchmarkError, match="visibility deadline"):
                await runner.visible(case)

    asyncio.run(run())


def test_invalid_measured_response_is_exported_as_failure() -> None:
    async def run() -> None:
        async with httpx.AsyncClient() as client:
            runner = make_runner(Config(documents=10), client)

            async def failed(_: int) -> Sample:
                return Sample(1.0, 200, "contract")

            with pytest.raises(BenchmarkError, match="Measured requests"):
                await runner.measure("malformed", "search", 1, 3, failed)
            assert runner.report["results"][0]["successes"] == 0
            assert runner.report["results"][0]["contract_errors"] == 3

    asyncio.run(run())


def test_deployment_closes_the_already_open_backend_client(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        config = Config(documents=10, requests=1, warmup_requests=0, scenarios=("common",))
        env = DisposableEnvironment(config)
        env.url = URL
        env.token = TOKEN
        process = MagicMock()
        process.poll.return_value = None
        env.process = process
        env.metadata = {
            "os": "test",
            "logical_cpus": 2,
            "docker_cpus": 2,
            "docker_memory_bytes": 8 * 1024**3,
        }

        def backend_response(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/_count"):
                return httpx.Response(200, json={"count": 0})
            return httpx.Response(200, json={env.index: {}})

        backend = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(backend_response))
        await backend.get("/")  # Readiness already opened the client before returning it.
        service = httpx.AsyncClient(
            base_url=URL,
            transport=httpx.MockTransport(SyntheticService()),
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

        async def prepared_backend(environment: DisposableEnvironment) -> httpx.AsyncClient:
            return backend

        monkeypatch.setattr("benchmarks.__main__.prepare_backend", prepared_backend)
        monkeypatch.setattr("benchmarks.__main__.validate_index", lambda metadata, alias: None)
        monkeypatch.setattr("benchmarks.__main__.httpx.AsyncClient", lambda **kwargs: service)
        monkeypatch.setattr(env, "start_service", lambda: None)
        monkeypatch.setattr(env, "snapshot", lambda phase: {"phase": phase, "available": False})
        report = initial_report(config, env.run_id)
        await run_deployment(env, report)
        assert backend.is_closed and service.is_closed
        assert report["loaded_corpus_size"] == 10
        assert report["cleanup"]["documents_removed"] is True

    asyncio.run(run())


def test_baseline_and_explicit_thresholds(tmp_path: Path) -> None:
    from benchmarks.runner import threshold_failures

    config = Config(documents=10)
    report = initial_report(config, RUN_ID)
    report["results"] = [summarize("common", "search", [Sample(10, 200)], 1, 10, 1)]
    assert threshold_failures(report, config) == []
    assert len(threshold_failures(report, Config(max_p95_ms=5, max_p99_ms=5))) == 2
    baseline = tmp_path / "baseline.json"
    baseline.write_text(
        json.dumps({**report, "origin": "separate-tantivy-measurement"}), encoding="utf-8"
    )
    comparison = compare_baseline(report, baseline)
    assert comparison["comparisons"][0]["comparable"] is True
    report["comparison_context"]["seed"] = 99
    comparison = compare_baseline(report, baseline)
    assert comparison["context_differences"] == ["seed"]
    assert comparison["comparisons"][0]["ratios"] == {}
    baseline.write_text('{"schema_version": 1}', encoding="utf-8")
    with pytest.raises(ValueError):
        compare_baseline(report, baseline)


def test_main_exports_failure_without_sensitive_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failed_start(self: DisposableEnvironment) -> None:
        raise RuntimeError(f"Authorization: Bearer {TOKEN}")

    monkeypatch.setattr(DisposableEnvironment, "start", failed_start)
    assert main(["--output", str(tmp_path)]) == 1
    exports = list(tmp_path.glob("*/results.json"))
    assert len(exports) == 1
    text = exports[0].read_text(encoding="utf-8")
    assert TOKEN not in text and "Authorization" not in text
    assert json.loads(text)["status"] == "failed"
