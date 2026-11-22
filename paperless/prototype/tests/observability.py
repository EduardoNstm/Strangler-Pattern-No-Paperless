"""Observabilidade dos testes (Lab Semana 8): logs estruturados e métricas.

Plugin de pytest carregado pelo conftest. Não exige mudança nos testes: mede as
três formas de chamada que eles usam e grava

- ``logs/test-run.jsonl``  — um evento JSON por linha, para depuração;
- ``reports/metrics.json`` — tempo de resposta, latência e erros por alvo.

Nunca registra query string, corpo, cabeçalho nem linha de comando completa:
esses campos carregam tokens e senhas dos usuários de teste.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import uuid
from collections import defaultdict
from datetime import datetime
from datetime import timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parent
LOG_FILE = ROOT / "logs" / "test-run.jsonl"
METRICS_FILE = ROOT / "reports" / "metrics.json"
RUN_ID = uuid.uuid4().hex[:12]

_state: dict = {"test": None, "log": None, "started": 0.0}
_calls: list[dict] = []
_tests: list[dict] = []


def log(event: str, **fields: object) -> None:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "run_id": RUN_ID,
        "test": _state["test"],
        "event": event,
        **fields,
    }
    _state["log"].write(json.dumps(record, ensure_ascii=False) + "\n")
    _state["log"].flush()


def endpoint(method: str, url: str) -> str:
    """'GET /api/documents/{id}/': path only, ids collapsed so calls aggregate."""
    path = re.sub(r"/\d+(?=/|$)", "/{id}", urlsplit(url).path)
    return f"{method.upper()} {path or '/'}"


def record(
    kind: str,
    target: str,
    status: int | None,
    duration_ms: float,
    *,
    ttfb_ms: float | None = None,
    error: str | None = None,
) -> None:
    call = {
        "kind": kind,
        "target": target,
        "status": status,
        "duration_ms": round(duration_ms, 2),
    }
    if ttfb_ms is not None:
        call["ttfb_ms"] = round(ttfb_ms, 2)
    if error:
        call["error"] = error
    _calls.append({**call, "test": _state["test"]})
    log(kind, **call)


def is_error(call: dict) -> bool:
    if call.get("error") or call["status"] is None:
        return True
    if call["kind"] == "probe":
        return call["status"] != 0
    return call["status"] >= 500  # 4xx is often what a negative test expects


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def summarize(calls: list[dict]) -> list[dict]:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for call in calls:
        groups[(call["kind"], call["target"])].append(call)
    rows = []
    for (kind, target), items in sorted(groups.items()):
        durations = [c["duration_ms"] for c in items]
        ttfb = [c["ttfb_ms"] for c in items if "ttfb_ms" in c]
        row = {
            "kind": kind,
            "target": target,
            "count": len(items),
            "errors": sum(is_error(c) for c in items),
            "p50_ms": percentile(durations, 0.5),
            "p95_ms": percentile(durations, 0.95),
            "max_ms": max(durations),
        }
        if kind != "probe":
            row["http_4xx"] = sum(400 <= (c["status"] or 0) < 500 for c in items)
        if ttfb:
            row["latency_p50_ms"] = percentile(ttfb, 0.5)
            row["latency_p95_ms"] = percentile(ttfb, 0.95)
        rows.append(row)
    return rows


# --- instrumentation -------------------------------------------------------


def _probe_target(cmd: object) -> str:
    """Safe label for a subprocess: never the full argv (it can hold passwords)."""
    if not isinstance(cmd, (list, tuple)) or not cmd:
        return "subprocess"
    args = [str(part) for part in cmd]
    if args[:2] != ["docker", "compose"]:
        return Path(args[0]).name
    rest, skip = [], False
    for part in args[2:]:
        if skip:
            skip = False
        elif part in ("--env-file", "-f", "-e", "--env", "-u", "--user", "-w"):
            skip = True  # the value may be a secret (-e TOKEN=...)
        elif not part.startswith("-") and "=" not in part:
            rest.append(part)
    return "compose " + " ".join(rest[:3])


def _timed_subprocess_run(*args, **kwargs):
    target = _probe_target(args[0] if args else kwargs.get("args"))
    started = time.perf_counter()
    try:
        proc = _original_run(*args, **kwargs)
    except Exception as exc:
        record("probe", target, None, _elapsed(started), error=type(exc).__name__)
        raise
    record("probe", target, proc.returncode, _elapsed(started))
    return proc


def _elapsed(started: float) -> float:
    return (time.perf_counter() - started) * 1000


def _on_browser_finished(request) -> None:
    try:
        if request.resource_type not in ("document", "xhr", "fetch"):
            return  # scripts, fonts and images would drown the API calls
        timing = request.timing
        response = request.response()
        waited = timing["responseStart"] - timing["requestStart"]
        record(
            "http_browser",
            endpoint(request.method, request.url),
            response.status if response else None,
            max(timing["responseEnd"], 0),
            ttfb_ms=waited if timing["requestStart"] >= 0 and waited >= 0 else None,
        )
    except Exception as exc:  # observability must never fail a test
        log("observability_error", where="browser", error=type(exc).__name__)


def _on_browser_failed(request) -> None:
    try:
        target = endpoint(request.method, request.url)
        if request.failure == "net::ERR_ABORTED":
            # The browser cancels pending calls on navigation: not a failure.
            log("http_browser_aborted", target=target)
            return
        record("http_browser", target, None, 0, error=request.failure or "failed")
    except Exception as exc:
        log("observability_error", where="browser", error=type(exc).__name__)


def _instrument_playwright() -> None:
    try:
        from playwright.sync_api import APIRequestContext
        from playwright.sync_api import Browser
    except ImportError:  # contract tests alone do not need Playwright
        return

    def timed(original, method):
        def call(self, url_or_request, *args, **kwargs):
            url = getattr(url_or_request, "url", url_or_request)
            target = endpoint(kwargs.get("method") or method, str(url))
            started = time.perf_counter()
            try:
                response = original(self, url_or_request, *args, **kwargs)
            except Exception as exc:
                error = type(exc).__name__
                record("http_api", target, None, _elapsed(started), error=error)
                raise
            record("http_api", target, response.status, _elapsed(started))
            return response

        return call

    # page.request.get/post(...) bypasses the page events, so wrap it directly.
    for name in ("get", "post", "put", "patch", "delete", "head", "fetch"):
        original = getattr(APIRequestContext, name)
        setattr(APIRequestContext, name, timed(original, "GET" if name == "fetch" else name))

    new_context = Browser.new_context

    def observed_context(self, *args, **kwargs):
        # Covers the `page` fixture and contexts a test opens by hand.
        context = new_context(self, *args, **kwargs)
        context.on("requestfinished", _on_browser_finished)
        context.on("requestfailed", _on_browser_failed)
        return context

    Browser.new_context = observed_context


# --- pytest hooks ----------------------------------------------------------

_original_run = subprocess.run


def pytest_configure(config: pytest.Config) -> None:
    LOG_FILE.parent.mkdir(exist_ok=True)
    METRICS_FILE.parent.mkdir(exist_ok=True)
    _state["log"] = LOG_FILE.open("w", encoding="utf-8")
    _state["started"] = time.perf_counter()
    subprocess.run = _timed_subprocess_run
    _instrument_playwright()
    log("session_start", pytest=pytest.__version__)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item):
    _state["test"] = item.nodeid
    log("test_start")
    yield
    _state["test"] = None


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    # shortcut: teardown failures are not recorded, add when a fixture teardown can fail
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        entry = {
            "test": report.nodeid,
            "outcome": report.outcome,
            "duration_ms": round(report.duration * 1000, 2),
        }
        if report.failed:
            entry["error"] = report.longreprtext[-2000:]
        _tests.append(entry)
        log("test_end", **{k: v for k, v in entry.items() if k != "test"})


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if _state["log"] is None:
        return
    outcomes = [t["outcome"] for t in _tests]
    metrics = {
        "run_id": RUN_ID,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duration_s": round(time.perf_counter() - _state["started"], 2),
        "tests": {
            "total": len(_tests),
            **{name: outcomes.count(name) for name in ("passed", "failed", "skipped")},
            "items": _tests,
        },
        "calls": {
            "total": len(_calls),
            "errors": sum(is_error(c) for c in _calls),
            "by_target": summarize(_calls),
        },
    }
    METRICS_FILE.write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log("session_end", exitstatus=int(exitstatus), **{
        k: v for k, v in metrics["tests"].items() if k != "items"
    })
    subprocess.run = _original_run
    _state["log"].close()
    _state["log"] = None


def pytest_terminal_summary(terminalreporter) -> None:
    rows = summarize(_calls)
    if not rows:
        return
    terminalreporter.section("observabilidade: tempo de resposta por alvo (ms)")
    terminalreporter.write_line(
        f"{'tipo':<13}{'n':>4}{'erros':>6}{'p50':>9}{'p95':>9}{'max':>9}  alvo"
    )
    for row in sorted(rows, key=lambda r: -r["p95_ms"]):
        terminalreporter.write_line(
            f"{row['kind']:<13}{row['count']:>4}{row['errors']:>6}"
            f"{row['p50_ms']:>9.1f}{row['p95_ms']:>9.1f}{row['max_ms']:>9.1f}"
            f"  {row['target']}"
        )
    terminalreporter.write_line(f"log: {LOG_FILE}")
    terminalreporter.write_line(f"métricas: {METRICS_FILE}")
