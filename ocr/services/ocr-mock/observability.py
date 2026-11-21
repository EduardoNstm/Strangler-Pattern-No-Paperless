"""Bounded Prometheus instruments and content-free W3C structured spans.

Counters are per process and reset on restart; recovery has separate counters.
Trace spans use the structured log stream, allowing collection without a new
mandatory daemon. Only validated traceparent is propagated; baggage/tracestate
and arbitrary headers never enter logs or durable job metadata.
"""

from contextlib import contextmanager
import contextvars
import ctypes
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
import uuid

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z")
PARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})\Z")
CURRENT_TRACE = contextvars.ContextVar("ocr_trace", default=None)


def identifier(value, secrets=()):
    if (not isinstance(value, str) or not IDENTIFIER.fullmatch(value)
            or any(secret and secret in value for secret in secrets)):
        return None
    return value


class Trace:
    def __init__(self, parent=None):
        match = PARENT.fullmatch(parent) if isinstance(parent, str) else None
        if match and int(match[1], 16) and int(match[2], 16):
            self.trace_id, self.parent_id, self.flags = match.groups()
        else:
            self.trace_id, self.parent_id, self.flags = uuid.uuid4().hex, None, "01"
        self.span_id = uuid.uuid4().hex[:16]

    @property
    def traceparent(self):
        return f"00-{self.trace_id}-{self.span_id}-{self.flags}"

    def fields(self):
        return {"trace_id": self.trace_id, "span_id": self.span_id,
                "parent_span_id": self.parent_id}


def log_span(name, trace, started, status="ok"):
    logging.getLogger("ocr_mock").info(json.dumps({
        "event": "trace_span", "name": name, **trace.fields(),
        "duration_ms": round((time.monotonic() - started) * 1000, 2),
        "status": status}, separators=(",", ":"), sort_keys=True))


@contextmanager
def span(name, parent=None):
    current = CURRENT_TRACE.get()
    trace = Trace(parent or (current.traceparent if current else None))
    token = CURRENT_TRACE.set(trace)
    started = time.monotonic()
    status = "ok"
    try:
        yield trace
    except BaseException:
        status = "error"
        raise
    finally:
        log_span(name, trace, started, status)
        CURRENT_TRACE.reset(token)


def resident_memory_bytes():
    try:
        if os.name == "nt":
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize",
                    "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                    "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            kernel = ctypes.WinDLL("kernel32")
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            psapi = ctypes.WinDLL("psapi")
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
            if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return counters.WorkingSetSize
        else:
            return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError, AttributeError):
        pass
    return None


class Metrics:
    STATUSES = ("accepted", "completed", "failed", "cancelled", "expired")
    RECOVERY = ("accepted", "running", "completed", "failed", "cancelled")
    PHASES = ("persistence", "recovery")
    BUCKETS = {"processing_seconds": (.1, .5, 1, 5, 10, 30, 60, 120, 300),
               "pages": (1, 2, 5, 10, 25, 50, 100, 500)}

    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = dict.fromkeys(self.STATUSES, 0)
        self.recovered = dict.fromkeys(self.RECOVERY, 0)
        self.failures = dict.fromkeys(self.PHASES, 0)
        self.histograms = {name: [0, 0.0, [0] * len(buckets)] for name, buckets in self.BUCKETS.items()}

    def job(self, status):
        with self.lock:
            self.jobs[status] += 1

    def recovery(self, status):
        with self.lock:
            self.recovered[status] += 1

    def failure(self, phase):
        with self.lock:
            self.failures[phase] += 1

    def observe(self, name, value):
        with self.lock:
            histogram = self.histograms[name]
            histogram[0] += 1
            histogram[1] += value
            for index, bound in enumerate(self.BUCKETS[name]):
                histogram[2][index] += value <= bound

    def render(self, capacity):
        lines = []
        def family(name, kind, help_text):
            lines.extend([f"# HELP ocr_{name} {help_text}", f"# TYPE ocr_{name} {kind}"])
        with self.lock:
            for name, values, label in (("jobs_total", self.jobs, "status"),
                                         ("recovered_jobs_total", self.recovered, "status"),
                                         ("storage_failures_total", self.failures, "phase")):
                family(name, "counter", "Process-local lifecycle events.")
                lines.extend(f'ocr_{name}{{{label}="{key}"}} {value}' for key, value in values.items())
            for name, (count, total, buckets) in self.histograms.items():
                family(name, "histogram", "OCR numeric observations.")
                for bound, count_in_bucket in zip(self.BUCKETS[name], buckets):
                    lines.append(f'ocr_{name}_bucket{{le="{bound}"}} {count_in_bucket}')
                lines.extend([f'ocr_{name}_bucket{{le="+Inf"}} {count}',
                              f"ocr_{name}_count {count}", f"ocr_{name}_sum {total}"])
        for name in ("workers_busy", "queue_depth", "saturation", "reserved_bytes"):
            family(name, "gauge", "Current bounded runtime capacity.")
            lines.append(f"ocr_{name} {capacity[name]}")
        memory = resident_memory_bytes()
        if memory is not None:
            family("resident_memory_bytes", "gauge", "Current process resident memory in bytes.")
            lines.append(f"ocr_resident_memory_bytes {memory}")
        return ("\n".join(lines) + "\n").encode("ascii")


METRICS = Metrics()
