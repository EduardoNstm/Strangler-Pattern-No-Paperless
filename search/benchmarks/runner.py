"""Bounded asyncio workers over HTTPX; every measured response is checked."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import partial
from time import perf_counter
from typing import Any

import httpx
from pydantic import ValidationError

from benchmarks.config import BenchmarkError, Config, validate_target
from benchmarks.corpus import Document, Scenario, generate_corpus, scenario, search_scenarios
from benchmarks.results import Sample, summarize
from search_service.application.projections import payload_checksum
from search_service.contracts import (
    CapabilitiesResponse,
    IndexDocumentRequest,
    IndexDocumentResponse,
    SearchRequest,
    SearchResponse,
)

SEARCH_PATH = "/internal/v1/search"
DOCUMENT_PATH = "/internal/v1/index/documents"


class ContractError(BenchmarkError):
    pass


class NotVisible(ContractError):
    pass


def validate_search(response: httpx.Response, case: Scenario) -> None:
    try:
        result = SearchResponse.model_validate_json(response.content)
    except ValueError, ValidationError:
        raise ContractError("Search response violates the JSON contract.") from None
    pagination = case.request.pagination
    if (result.pagination.page, result.pagination.page_size) != (
        pagination.page,
        pagination.page_size,
    ):
        raise ContractError("Response pagination does not match the request.")
    ids = [hit.document_id for hit in result.results]
    if len(ids) != len(set(ids)):
        raise ContractError("Search response contains duplicate documents.")
    if set(ids) - set(case.request.authorization_scope.allowed_document_ids):
        raise ContractError("Search response contains unauthorized documents.")
    offset = (pagination.page - 1) * pagination.page_size
    expected = list(case.expected_ids[offset : offset + pagination.page_size])
    if result.pagination.total != len(case.expected_ids) or ids != expected:
        raise NotVisible("Search results do not match the expected synthetic corpus.")
    if case.require_highlights:
        for hit in result.results:
            if (
                not hit.highlights
                or not hit.snippet
                or hit.snippet != hit.highlights[0].fragment
                or not any(highlight.spans for highlight in hit.highlights)
            ):
                raise ContractError("Expected synthetic snippets and highlights are absent.")


def check_status(response: httpx.Response, expected_status: int) -> None:
    if response.status_code in {401, 403}:
        raise BenchmarkError("Test M2M authentication or permissions were rejected.")
    if response.status_code != expected_status:
        raise BenchmarkError("HTTP operation failed or is not implemented by this SEARCH revision.")


async def wait_ready(client: httpx.AsyncClient, seconds: float) -> None:
    try:
        async with asyncio.timeout(seconds):
            for _ in range(max(1, int(seconds / 0.1) + 1)):
                try:
                    response = await client.get("/health/ready")
                    if response.status_code == 200:
                        body = response.json()
                        if body.get("status") != "READY" or not isinstance(
                            body.get("service"), str
                        ):
                            raise ContractError("Readiness response violates the contract.")
                        return
                    if response.status_code != 503:
                        check_status(response, 200)
                except httpx.ConnectError, httpx.TimeoutException:
                    pass
                await asyncio.sleep(0.1)
    except TimeoutError:
        pass
    raise BenchmarkError("SEARCH readiness deadline exceeded.")


class Runner:
    def __init__(
        self,
        config: Config,
        client: httpx.AsyncClient,
        *,
        url: str,
        token: str,
        run_id: str,
        index: str,
        owned: bool,
        report: dict[str, Any],
    ) -> None:
        validate_target(url, token, owned=owned, index=index, run_id=run_id)
        self.config = config
        self.client = client
        self.report = report
        self.attempted_ids: set[int] = set()
        self.index_generation: str | None = None
        base = int(run_id[:10], 16) * 100_001
        self.documents = generate_corpus(config.corpus_size, config.seed, base)

    async def search(self, case: Scenario) -> httpx.Response:
        return await self.client.post(SEARCH_PATH, json=case.request.model_dump(mode="json"))

    @staticmethod
    def revision_payload(document: Document, version: int) -> dict[str, Any]:
        payload = {**document.payload, "source_version": version}
        if version == 2:
            payload["content"] = payload["content"].replace("benchoriginal", "benchupdated")
            payload["modified_at"] = "2025-01-01T00:00:00Z"
        return payload

    async def put(self, document: Document, version: int = 1) -> httpx.Response:
        self.attempted_ids.add(document.document_id)  # Includes ambiguous timeouts for cleanup.
        payload = self.revision_payload(document, version)
        return await self.client.put(f"{DOCUMENT_PATH}/{document.document_id}", json=payload)

    async def delete(self, document_id: int, version: int = 3) -> httpx.Response:
        if document_id not in self.attempted_ids:
            raise BenchmarkError("Cleanup refused an ID not owned by this execution.")
        return await self.client.delete(
            f"{DOCUMENT_PATH}/{document_id}", params={"source_version": version}
        )

    def validate_put(self, response: httpx.Response, document: Document, version: int) -> None:
        try:
            result = IndexDocumentResponse.model_validate_json(response.content)
        except ValueError:
            raise ContractError("Index response violates the JSON contract.") from None
        if (result.document_id, result.source_version) != (document.document_id, version):
            raise ContractError("Index response refers to a different document or revision.")
        expected = IndexDocumentRequest.model_validate(self.revision_payload(document, version))
        if result.payload_checksum != payload_checksum(document.document_id, expected):
            raise ContractError("Index response checksum differs from the submitted projection.")
        if self.index_generation is not None and result.index_generation != self.index_generation:
            raise ContractError("Index generation changed during the benchmark.")
        self.index_generation = result.index_generation

    @staticmethod
    def validate_delete(response: httpx.Response) -> None:
        if response.content:
            raise ContractError("Delete response must have an empty body.")

    async def sample(
        self,
        operation: Callable[[], Awaitable[httpx.Response]],
        validate: Callable[[httpx.Response], None],
        expected_status: int,
    ) -> Sample:
        start = perf_counter()
        response = None
        error = None
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                response = await operation()
            elapsed = (perf_counter() - start) * 1000
            if response.status_code in {401, 403}:
                error = "authentication"
            elif response.status_code != expected_status:
                error = "http"
            else:
                try:
                    validate(response)
                except ContractError:
                    error = "contract"
        except httpx.TimeoutException, TimeoutError:
            elapsed = (perf_counter() - start) * 1000
            error = "timeout"
        except httpx.HTTPError:
            elapsed = (perf_counter() - start) * 1000
            error = "transport"
        return Sample(elapsed, response.status_code if response is not None else None, error)

    async def measure(
        self,
        name: str,
        operation: str,
        concurrency: int,
        count: int,
        request: Callable[[int], Awaitable[Sample]],
        *,
        timed: bool = False,
    ) -> dict[str, Any]:
        samples = []
        positions = iter(range(count))
        start = perf_counter()
        deadline = start + self.config.duration_seconds if timed else float("inf")

        async def worker() -> None:
            for position in positions:
                if timed and self.config.requests_per_second is not None:
                    due = start + position / self.config.requests_per_second
                    if due >= deadline:
                        return
                    await asyncio.sleep(max(0, due - perf_counter()))
                if perf_counter() >= deadline:
                    return
                samples.append(await request(position))

        async with asyncio.TaskGroup() as group:
            for _ in range(min(concurrency, count)):
                group.create_task(worker())
        row = summarize(
            name, operation, samples, perf_counter() - start, len(self.documents), concurrency
        )
        self.report["results"].append(row)
        print(
            f"{name}: {row['successes']}/{row['requests']} valid; "
            f"p95={row['p95_ms']:.2f} ms; {row['successful_per_second']:.2f} successful/s",
            flush=True,
        )
        if row["failures"]:
            raise BenchmarkError(
                "Measured requests failed HTTP, transport, authentication or contract checks."
            )
        return row

    async def visible(self, case: Scenario) -> float:
        start = perf_counter()
        try:
            async with asyncio.timeout(self.config.visibility_seconds):
                for _ in range(max(1, int(self.config.visibility_seconds / 0.1) + 1)):
                    try:
                        # Inspect all expected pages to catch missing IDs, duplicates and leakage.
                        pages = max(1, (len(case.expected_ids) + 99) // 100)
                        for page in range(1, pages + 1):
                            query = case.request.model_copy(
                                update={
                                    "pagination": case.request.pagination.model_copy(
                                        update={"page": page, "page_size": 100}
                                    )
                                }
                            )
                            paged = replace(case, request=query)
                            response = await self.search(paged)
                            check_status(response, 200)
                            validate_search(response, paged)
                        return perf_counter() - start
                    except NotVisible:
                        await asyncio.sleep(0.1)
        except TimeoutError:
            pass
        raise BenchmarkError("Synthetic corpus visibility deadline exceeded.")

    async def preflight(self) -> None:
        await wait_ready(self.client, self.config.readiness_seconds)
        response = await self.client.get("/internal/v1/capabilities")
        check_status(response, 200)
        try:
            capabilities = CapabilitiesResponse.model_validate_json(response.content)
        except ValueError:
            raise ContractError("Capabilities response violates the JSON contract.") from None
        if not all(capabilities.capabilities.model_dump().values()):
            raise ContractError("Required synchronous capabilities are unavailable.")
        self.index_generation = capabilities.index_generation
        self.report["search_contract"] = {
            "schema_version": capabilities.schema_version,
            "contract_version": capabilities.contract_version,
            "index_generation": capabilities.index_generation,
            "checksum_algorithm": capabilities.checksum_algorithm,
        }
        empty = scenario("empty_index", self.documents, expected_ids=[])
        response = await self.search(empty)
        check_status(response, 200)
        validate_search(response, empty)
        # A real write/search/update/delete probe proves capabilities and all three permissions.
        probe = generate_corpus(1, self.config.seed, self.documents[-1].document_id + 1)
        doc = probe[0]
        for version, query in ((1, "benchoriginal"), (2, "benchupdated")):
            response = await self.put(doc, version)
            check_status(response, 200)
            self.validate_put(response, doc, version)
            await self.visible(scenario("probe", probe, query=query))
        response = await self.delete(doc.document_id)
        check_status(response, 204)
        self.validate_delete(response)
        await self.visible(scenario("probe_deleted", probe, expected_ids=[]))

    async def write_batch(
        self, name: str, operation: str, documents: list[Document], version: int
    ) -> dict[str, Any]:
        async def request(position: int) -> Sample:
            doc = documents[position]
            if operation == "delete":
                return await self.sample(
                    lambda: self.delete(doc.document_id, version), self.validate_delete, 204
                )
            return await self.sample(
                lambda: self.put(doc, version),
                lambda response: self.validate_put(response, doc, version),
                200,
            )

        return await self.measure(
            name, operation, self.config.write_clients, len(documents), request
        )

    async def confirm_writes(self, row: dict[str, Any], case: Scenario) -> None:
        elapsed = await self.visible(case)
        row["visibility_poll_seconds"] = elapsed
        row["searchable_elapsed_seconds"] = row["duration_seconds"] + elapsed
        row["searchable_documents_per_second"] = (
            row["successes"] / row["searchable_elapsed_seconds"]
        )

    async def cleanup(self) -> None:
        if not self.attempted_ids:
            self.report["cleanup"]["documents_removed"] = True
            return
        ids = sorted(self.attempted_ids)
        positions = iter(ids)
        failures = []

        async def worker() -> None:
            for document_id in positions:
                sample = await self.sample(
                    partial(self.delete, document_id, 4), self.validate_delete, 204
                )
                if sample.error:
                    failures.append(document_id)

        async with asyncio.TaskGroup() as group:
            for _ in range(self.config.write_clients):
                group.create_task(worker())
        self.report["cleanup"]["attempted_documents"] = len(ids)
        self.report["cleanup"]["failed_documents"] = len(failures)
        if failures:
            raise BenchmarkError("Cleanup could not confirm every owned document deletion.")
        await self.visible(scenario("cleanup", self.documents, allowed_ids=ids, expected_ids=[]))
        self.report["cleanup"]["documents_removed"] = True

    async def run(self) -> None:
        try:
            await self.preflight()
            row = await self.write_batch("initial_upsert", "index", self.documents, 1)
            await self.confirm_writes(row, scenario("corpus", self.documents))
            self.report["loaded_corpus_size"] = len(self.documents)
            from search_service.embeddings import MODEL_ID

            self.report["retrieval"] = {
                "strategies": list(self.config.strategies),
                "model": MODEL_ID if self.config.embedding_model_path else None,
                "combination": "rrf-60",
                "dimensions": 384,
                "document_chunk_limit": 64,
                "model_token_limit": 128,
            }
            for strategy in self.config.strategies:
                if strategy == "lexical":
                    continue
                for concurrency in self.config.clients:
                    case = scenario(strategy, self.documents)
                    query = case.request.model_copy(
                        update={
                            "strategy": strategy,
                            "include_metadata": True,
                            "sort": case.request.sort.model_copy(
                                update={"field": "relevance", "direction": "desc"}
                            ),
                        }
                    )

                    def validate_vector(
                        response: httpx.Response, query: SearchRequest = query
                    ) -> None:
                        try:
                            result = SearchResponse.model_validate_json(response.content)
                        except ValueError:
                            raise ContractError("Vector response violates contract.") from None
                        ids = [hit.document_id for hit in result.results]
                        if (
                            not result.index_generation
                            or not ids
                            or len(ids) != len(set(ids))
                            or set(ids) - set(query.authorization_scope.allowed_document_ids)
                            or any(
                                hit.indexed_at is None or hit.source_version != 1
                                for hit in result.results
                            )
                        ):
                            raise ContractError(
                                "Vector results failed authorization/version checks."
                            )

                    async def vector_request(
                        _: int,
                        query: SearchRequest = query,
                        validator: Callable[[httpx.Response], None] = validate_vector,
                    ) -> Sample:
                        return await self.sample(
                            lambda: self.client.post(
                                SEARCH_PATH, json=query.model_dump(mode="json")
                            ),
                            validator,
                            200,
                        )

                    await self.measure(
                        strategy,
                        "search",
                        concurrency,
                        self.config.requests,
                        vector_request,
                        timed=True,
                    )
            for concurrency in self.config.clients:
                for case in search_scenarios(self.documents):
                    if case.name not in self.config.scenarios:
                        continue
                    for _ in range(self.config.warmup_requests):
                        response = await self.search(case)
                        check_status(response, 200)
                        validate_search(response, case)

                    async def request(_: int, selected: Scenario = case) -> Sample:
                        return await self.sample(
                            partial(self.search, selected),
                            partial(validate_search, case=selected),
                            200,
                        )

                    await self.measure(
                        case.name, "search", concurrency, self.config.requests, request, timed=True
                    )
            mutated = self.documents[: self.config.mutation_documents]

            # A mixed workload measures real read/write contention, with idempotent writes
            # at the currently stored revision so it does not alter later corpus assertions.
            async def concurrent(position: int) -> Sample:
                if position % 2:
                    doc = self.documents[position % len(self.documents)]
                    return await self.sample(
                        lambda: self.put(doc, 1),
                        lambda response: self.validate_put(response, doc, 1),
                        200,
                    )
                case = scenario("concurrent", self.documents)
                return await self.sample(
                    partial(self.search, case), partial(validate_search, case=case), 200
                )

            await self.measure(
                "concurrent_reads_upserts",
                "mixed",
                self.config.write_clients,
                self.config.requests,
                concurrent,
                timed=True,
            )
            updated_ids = [doc.document_id for doc in mutated]
            row = await self.write_batch("update_upsert", "update", mutated, 2)
            await self.confirm_writes(
                row,
                scenario("updated", self.documents, query="benchupdated", expected_ids=updated_ids),
            )
            await self.visible(
                scenario(
                    "old_revision_absent",
                    self.documents,
                    query="benchoriginal",
                    expected_ids=[doc.document_id for doc in self.documents[len(mutated) :]],
                )
            )
            row = await self.write_batch("delete", "delete", mutated, 3)
            await self.confirm_writes(
                row,
                scenario(
                    "deleted",
                    self.documents,
                    expected_ids=[doc.document_id for doc in self.documents[len(mutated) :]],
                ),
            )
        except httpx.HTTPError:
            raise BenchmarkError(
                "SEARCH transport failed outside the measurement window."
            ) from None
        finally:
            await self.cleanup()


def threshold_failures(report: dict[str, Any], config: Config) -> list[dict[str, Any]]:
    failures = []
    for row in report["results"]:
        if row["operation"] != "search":
            continue
        for metric, limit, above in (
            ("p95_ms", config.max_p95_ms, True),
            ("p99_ms", config.max_p99_ms, True),
            ("successful_per_second", config.min_successful_per_second, False),
        ):
            if limit is not None and ((row[metric] > limit) if above else (row[metric] < limit)):
                failures.append(
                    {
                        "scenario": row["scenario"],
                        "concurrency": row["concurrency"],
                        "metric": metric,
                        "observed": row[metric],
                        "limit": limit,
                    }
                )
    return failures
