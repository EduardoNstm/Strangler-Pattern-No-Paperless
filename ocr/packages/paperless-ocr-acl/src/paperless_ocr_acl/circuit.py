"""Thread-safe, process-local circuits shared by endpoint and breaker policy.

Workers have independent state; no distributed coordinator is required. A PID
in the registry key isolates forked Celery workers. Credentials never enter keys.
"""

import hashlib
import os
import threading
import time


class CircuitOpen(Exception):
    pass


class CircuitBreaker:
    def __init__(self, threshold=5, cooldown=60.0, clock=time.monotonic):
        self.threshold = threshold
        self.cooldown = cooldown
        self.clock = clock
        self.state = "CLOSED"
        self.failures = 0
        self.opened_at = 0.0
        self.generation = 0
        self.lock = threading.Lock()

    def acquire(self):
        with self.lock:
            if self.state == "OPEN":
                if self.clock() - self.opened_at < self.cooldown:
                    raise CircuitOpen()
                self.state = "HALF_OPEN"
                self.generation += 1
                return self.generation
            if self.state == "HALF_OPEN":
                raise CircuitOpen()
            return self.generation

    def finish(self, ticket, unavailable, *, probe_failed=False):
        with self.lock:
            # Late completions from before OPEN cannot release a newer probe.
            if ticket != self.generation or self.state == "OPEN":
                return
            if unavailable or (self.state == "HALF_OPEN" and probe_failed):
                self.failures += 1
                if self.state == "HALF_OPEN" or self.failures >= self.threshold:
                    self.state = "OPEN"
                    self.opened_at = self.clock()
                    self.generation += 1
            else:
                self.state = "CLOSED"
                self.failures = 0


_REGISTRY = {}
_LOCK = threading.Lock()


def _after_fork():
    global _LOCK, _REGISTRY
    _LOCK = threading.Lock()
    _REGISTRY = {}


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def endpoint_circuit(config):
    key = (os.getpid(), hashlib.sha256(config.endpoint.encode()).digest(),
           config.circuit_failure_threshold, config.circuit_cooldown_seconds)
    with _LOCK:
        if key not in _REGISTRY:
            _REGISTRY[key] = CircuitBreaker(key[2], key[3])
        return _REGISTRY[key]
