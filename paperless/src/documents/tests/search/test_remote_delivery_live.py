"""Fault injection only: all successful receipts originate in the real SEARCH.

Run via scripts/test_search_delivery.py. No task.apply(), eager execution,
mocked broker, database or successful HTTP response is used here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import timedelta
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from django.db import connection
from django.db import transaction
from django.utils import timezone

from documents.models import Document
from documents.models import SearchSyncState
from documents.search.remote.client import SearchClient
from documents.search.remote.exceptions import SearchServiceError
from documents.search.remote.reconciliation import run_search_sync
from documents.search.remote.sync import publish_document_search_sync
from documents.search.remote.sync import search_sync_transaction
from documents.tasks import recover_search_index
from documents.tasks import sync_document_to_search
from paperless.celery import app
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import TagFactory

pytestmark = [
    pytest.mark.live,
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        os.environ.get("SEARCH_DELIVERY_LIVE") != "1",
        reason="Requires disposable PostgreSQL, Redis and SEARCH; use the delivery runner.",
    ),
]


def wait_for(predicate, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError("Timed out waiting for real asynchronous delivery.")


def state_for(document_id):
    return SearchSyncState.objects.get(pk=document_id)


def confirmed(document_id, version=None):
    state = state_for(document_id)
    expected = version or state.source_version
    return state if state.last_synced_version == expected else None


@pytest.fixture
def delivery(settings, paperless_dirs, tmp_path):
    assert connection.vendor == "postgresql"
    assert not app.conf.task_always_eager
    assert app.conf.broker_url.startswith("redis://")
    upstream = settings.SEARCH_SERVICE_URL.rstrip("/")
    # Reject a scaffold/old image before waiting for confirmations it cannot emit.
    try:
        with SearchClient() as client:
            capabilities = client.get_capabilities()
    except SearchServiceError as error:
        pytest.fail(
            "SEARCH image must implement contract 1.0 with synchronous completed "
            f"receipts, checksum and persistent tombstones ({type(error).__name__}).",
        )
    assert capabilities.capabilities.synchronous_indexing
    assert capabilities.capabilities.persistent_tombstones
    assert capabilities.capabilities.monotonic_source_versions
    assert capabilities.capabilities.idempotent_replay
    assert capabilities.capabilities.payload_checksum
    faults = {"status": None, "retry_after": None, "gate": None}
    received = []
    entered = threading.Event()
    released = threading.Event()

    class Proxy(BaseHTTPRequestHandler):
        def handle_delivery(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            version = json.loads(body)["source_version"] if body else None
            received.append((self.command, version, time.monotonic()))
            status = faults["status"]
            if status is not None:
                self.send_response(status)
                if faults["retry_after"]:
                    self.send_header("Retry-After", faults["retry_after"])
                self.end_headers()
                return
            with httpx.Client(trust_env=False, timeout=20) as client:
                response = client.request(
                    self.command,
                    upstream + self.path,
                    content=body,
                    headers={
                        "Authorization": self.headers["Authorization"],
                        "Content-Type": "application/json",
                    },
                )
            if faults["gate"] is not None and version == faults["gate"]:
                entered.set()
                released.wait(40)
            try:
                self.send_response(response.status_code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(response.content)
            except (BrokenPipeError, ConnectionResetError):
                pass  # Expected after killing a worker with a response in flight.

        do_PUT = handle_delivery
        do_DELETE = handle_delivery

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    settings.SEARCH_SERVICE_URL = f"http://127.0.0.1:{server.server_port}"
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    settings.SEARCH_SYNC_DELIVERY_LEASE_SECONDS = 3
    processes = []
    logs = []
    app.control.purge()

    @contextmanager
    def process(kind="worker"):
        name = "delivery-" + uuid.uuid4().hex + "@localhost"
        environment = os.environ.copy()
        environment.update(
            PAPERLESS_DBNAME=connection.settings_dict["NAME"],
            PAPERLESS_SEARCH_SERVICE_URL=settings.SEARCH_SERVICE_URL,
            PAPERLESS_SEARCH_SERVICE_TIMEOUT="40",
            PAPERLESS_SEARCH_SYNC_DELIVERY_LEASE_SECONDS="3",
            PAPERLESS_DATA_DIR=str(settings.DATA_DIR),
            PAPERLESS_MEDIA_ROOT=str(settings.MEDIA_ROOT),
        )
        command = [
            sys.executable,
            "-m",
            "celery",
            "-A",
            "paperless",
            kind,
            "-l",
            "INFO",
        ]
        if kind == "worker":
            command += [
                "-Q",
                "search_index_events",
                "-P",
                "solo",
                "-n",
                name,
                "--prefetch-multiplier=1",
                "--without-gossip",
                "--without-mingle",
            ]
        else:
            command += ["--schedule", str(tmp_path / (name + ".db"))]
        log = (tmp_path / (name + ".log")).open("w+")
        Path(log.name).chmod(0o600)
        logs.append(log)
        child = subprocess.Popen(command, env=environment, stdout=log, stderr=log)
        processes.append(child)
        try:
            if kind == "worker":
                wait_for(lambda: app.control.ping(destination=[name], timeout=0.3))
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)

    def remote_source(document_id):
        # Inspect the actual OpenSearch backend, not a synthesized receipt.
        url = os.environ["SEARCH_DELIVERY_OPENSEARCH_URL"].rstrip("/")
        index = os.environ["SEARCH_DELIVERY_INDEX"]
        response = httpx.get(f"{url}/{index}/_doc/{document_id}", timeout=5)
        return response.json().get("_source", {})

    try:
        yield process, faults, received, entered, released, remote_source
    finally:
        released.set()
        for child in processes:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        app.control.purge()
        for log in logs:
            log.close()
            Path(log.name).unlink(missing_ok=True)


def test_commit_rollback_and_queue_isolation(delivery):
    process, _, received, _, _, remote = delivery
    with process():
        with pytest.raises(RuntimeError), transaction.atomic():
            rolled_back = DocumentFactory()
            raise RuntimeError("rollback")
        assert not SearchSyncState.objects.filter(pk=rolled_back.pk).exists()
        with search_sync_transaction():
            document = DocumentFactory(content="committed OCR")
            document.tags.add(TagFactory())
            assert received == []
        wait_for(lambda: confirmed(document.pk))
        assert remote(document.pk)["content"] == "committed OCR"
        assert (
            app.amqp.router.route({}, sync_document_to_search.name)["queue"].name
            == "search_index_events"
        )
        assert (
            app.amqp.router.route({}, "documents.tasks.consume_file")["queue"].name
            == "celery"
        )


def test_lost_publication_recovers_from_beat(delivery):
    process, _, received, _, _, remote = delivery
    environment = os.environ.copy()
    environment.update(
        PAPERLESS_DBNAME=connection.settings_dict["NAME"],
        PAPERLESS_REDIS="redis://127.0.0.1:1/0",
    )
    # A separate real producer commits while its broker connection is refused.
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import django; django.setup(); "
                "from paperless_testing.factories import DocumentFactory; "
                "DocumentFactory(title='lost publication', content='survives broker outage')"
            ),
        ],
        env=environment,
        capture_output=True,
        check=True,
        timeout=30,
    )
    document = Document.objects.get(title="lost publication")
    state = state_for(document.pk)
    assert state.last_error == "OperationalError"
    assert state.publish_attempt_count == 1
    assert state.last_synced_version == 0
    assert received == []
    with process(), process("beat"):
        wait_for(lambda: confirmed(document.pk))
    assert remote(document.pk)["content"] == "survives broker outage"


def test_transient_failure_retry_after_and_resume(delivery):
    process, faults, received, _, _, remote = delivery
    faults.update(status=429, retry_after="2")
    with process(), process("beat"):
        document = DocumentFactory(content="retry then real receipt")
        wait_for(lambda: state_for(document.pk).next_retry_at)
        state = state_for(document.pk)
        assert state.last_error == "SearchRateLimitError"
        assert state.attempt_count == 1
        assert state.last_synced_version == 0
        assert state.next_retry_at >= state.last_attempt_at + timedelta(seconds=2)
        faults["status"] = None
        wait_for(lambda: confirmed(document.pk))
        assert received[1][2] - received[0][2] >= 1.9
        assert state_for(document.pk).attempt_count == 2
        assert remote(document.pk)["content"] == "retry then real receipt"


def test_worker_killed_after_search_commit_recovers_without_redis_timeout(delivery):
    process, faults, _, entered, released, remote = delivery
    faults["gate"] = 1
    with process() as worker:
        document = DocumentFactory(content="worker lost after remote write")
        assert entered.wait(20)
        assert state_for(document.pk).last_synced_version == 0
        worker.kill()
        worker.wait(timeout=5)
    faults["gate"] = None
    released.set()
    # Simulate a lost message too: recovery must use the database, not redelivery.
    app.control.purge()
    SearchSyncState.objects.filter(pk=document.pk).update(
        last_published_at=timezone.now() - timedelta(minutes=2),
    )
    with process(), process("beat"):
        wait_for(lambda: confirmed(document.pk))
    assert state_for(document.pk).attempt_count == 2
    assert remote(document.pk)["content"] == "worker lost after remote write"


def test_out_of_order_receipt_cannot_complete_new_revision(delivery):
    process, faults, _, entered, released, remote = delivery
    faults["gate"] = 1
    with process():
        document = DocumentFactory(title="old")
        assert entered.wait(20)
        # This save needs the same root lock as the worker snapshot; it must
        # finish while the old HTTP response remains blocked.
        document.title = "new"
        document.save(update_fields=["title"])
        with process():
            wait_for(lambda: confirmed(document.pk, 2))
            released.set()
            wait_for(lambda: not state_for(document.pk).delivery_token)
    assert (
        state_for(document.pk).source_version
        == state_for(document.pk).last_synced_version
        == 2
    )
    assert remote(document.pk)["title"] == "new"


def test_permanent_error_needs_explicit_admin_retry(delivery):
    process, faults, received, _, _, _ = delivery
    faults["status"] = 401
    with process():
        document = DocumentFactory()
        wait_for(lambda: state_for(document.pk).blocked_reason)
        assert state_for(document.pk).blocked_reason == "SearchAuthenticationError"
        faults["status"] = None
        recover_search_index.delay()
        run_search_sync("reconcile")
        assert len(received) == 1
        assert state_for(document.pk).last_synced_version == 0
        run_search_sync("reconcile", retry_permanent=True)
        wait_for(lambda: confirmed(document.pk))


def test_versions_delete_restore_and_tombstone_replay(delivery):
    process, _, _, _, _, remote = delivery
    with process():
        document = DocumentFactory(content="original")
        version = DocumentFactory(
            root_document=document,
            version_index=1,
            content="latest OCR",
        )
        wait_for(lambda: confirmed(document.pk))
        assert not SearchSyncState.objects.filter(pk=version.pk).exists()
        assert remote(document.pk)["content"] == "latest OCR"
        document.delete()
        wait_for(lambda: confirmed(document.pk))
        tombstone = state_for(document.pk).source_version
        assert publish_document_search_sync(document.pk, tombstone, replay=True)
        document.restore(strict=False)
        wait_for(lambda: confirmed(document.pk))
        assert remote(document.pk)["content"] == "latest OCR"
        document_id = document.pk
        document.hard_delete()
        wait_for(lambda: confirmed(document_id))
        state = state_for(document_id)
        assert state.desired_operation == "DELETE"
        assert publish_document_search_sync(
            document_id,
            state.source_version,
            replay=True,
        )
        assert not Document.global_objects.filter(pk=document_id).exists()
