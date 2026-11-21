"""Real HTTPX transport orchestration, deterministic breaker and thread races."""

from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
from unittest.mock import patch

import httpx
import test_acl_limits as limits

acl = limits.acl

client_module = acl._client_module
circuit_module = acl._circuit_module
CircuitBreaker = circuit_module.CircuitBreaker
CircuitOpen = circuit_module.CircuitOpen


class CircuitStateTests(unittest.TestCase):
    def test_defaults_open_and_only_one_half_open_operation_then_recover(self):
        now = [0.0]
        circuit = CircuitBreaker(clock=lambda: now[0])
        for _ in range(5):
            circuit.finish(circuit.acquire(), True)
        self.assertEqual(circuit.state, "OPEN")
        with self.assertRaises(CircuitOpen):
            circuit.acquire()
        now[0] = 60
        barrier = threading.Barrier(20)
        def probe(_):
            barrier.wait()
            try:
                return circuit.acquire()
            except CircuitOpen:
                return None
        with ThreadPoolExecutor(max_workers=20) as pool:
            tickets = list(pool.map(probe, range(20)))
        winners = [ticket for ticket in tickets if ticket is not None]
        self.assertEqual(len(winners), 1)
        circuit.finish(winners[0], False)
        self.assertEqual((circuit.state, circuit.failures), ("CLOSED", 0))

    def test_failed_probe_reopens_and_stale_completion_cannot_close_it(self):
        now = [0.0]
        circuit = CircuitBreaker(1, 2, lambda: now[0])
        stale = circuit.acquire()
        circuit.finish(stale, True)
        now[0] = 2
        circuit.finish(circuit.acquire(), True)
        circuit.finish(stale, False)
        self.assertEqual(circuit.state, "OPEN")
        with self.assertRaises(CircuitOpen):
            circuit.acquire()

    def test_success_resets_consecutive_failures(self):
        circuit = CircuitBreaker()
        for _ in range(4):
            circuit.finish(circuit.acquire(), True)
        circuit.finish(circuit.acquire(), False)
        circuit.finish(circuit.acquire(), True)
        self.assertEqual((circuit.state, circuit.failures), ("CLOSED", 1))

    def test_failed_contract_probe_reopens_even_without_transport_failure(self):
        now = [0.0]
        circuit = CircuitBreaker(1, 1, lambda: now[0])
        circuit.finish(circuit.acquire(), True)
        now[0] = 1
        circuit.finish(circuit.acquire(), False, probe_failed=True)
        self.assertEqual(circuit.state, "OPEN")

    def test_invalid_breaker_configuration_is_typed(self):
        for variable, values in (
            ("CIRCUIT_FAILURE_THRESHOLD", ("0", "-1", "1.5", "bad")),
            ("CIRCUIT_COOLDOWN_SECONDS", ("0", "-1", "nan", "inf", "bad")),
        ):
            for value in values:
                with patch.dict("os.environ", {"PAPERLESS_OCR_ACL_" + variable: value}):
                    with self.assertRaises(acl.OCRACLParseError) as error:
                        acl.OCRACLConfig()
                self.assertEqual(error.exception.code, "configuration_error")

    def test_registry_is_endpoint_and_process_scoped_without_credentials(self):
        config = acl.OCRACLConfig()
        first = client_module.endpoint_circuit(config)
        config.api_token = "different-secret"
        self.assertIs(first, client_module.endpoint_circuit(config))
        with patch.object(circuit_module.os, "getpid", return_value=-123):
            self.assertIsNot(first, client_module.endpoint_circuit(config))
        config.endpoint += "/other"
        self.assertIsNot(first, client_module.endpoint_circuit(config))
        self.assertNotIn(config.api_token, repr(circuit_module._REGISTRY))


class CircuitHTTPTests(unittest.TestCase):
    respond = limits.ACLLimitsTests.respond
    artifact_response = limits.ACLLimitsTests.artifact_response

    def setUp(self):
        limits.ACLLimitsTests.setUp(self)
        self.circuit = CircuitBreaker()
        self.enterContext(patch.object(client_module, "endpoint_circuit", return_value=self.circuit))
        async def no_backoff(*args):
            pass
        self.enterContext(patch.object(client_module.RemoteOCRClient, "_esperar", side_effect=no_backoff))

    def parse(self):
        with acl.ACLDocumentParser() as parser:
            parser.parse(self.source, "application/pdf", produce_archive=False)

    def test_retries_count_once_per_operation_and_open_emits_no_http(self):
        def fail(request):
            raise httpx.ConnectError("transport", request=request)
        self.handler = fail
        for index in range(5):
            with self.assertRaises(acl.OCRACLParseError):
                self.parse()
            self.assertEqual(self.circuit.failures, index + 1)
        self.assertEqual(len(self.requests), 15)
        with self.assertRaises(acl.OCRACLParseError) as error:
            self.parse()
        self.assertEqual(error.exception.code, "CIRCUIT_OPEN")
        self.assertEqual(len(self.requests), 15)

    def test_document_and_option_errors_do_not_trip_but_unavailability_does(self):
        for code in ("INPUT_INVALID", "INVALID_OPTIONS", "LANGUAGE_UNAVAILABLE"):
            self.handler = lambda request: httpx.Response(400, json={"code": code})
            for _ in range(6):
                with self.assertRaises(acl.OCRACLParseError):
                    self.parse()
            self.assertEqual(self.circuit.failures, 0)
        self.handler = lambda request: httpx.Response(503, json={"code": "ENGINE_UNAVAILABLE"})
        with self.assertRaises(acl.OCRACLParseError):
            self.parse()
        self.assertEqual(self.circuit.failures, 1)
        self.handler = None
        self.parse()
        self.assertEqual(self.circuit.failures, 0)

    def test_poll_timeout_retries_only_existing_operation(self):
        def fail_poll(request):
            if request.method == "GET":
                raise httpx.ReadTimeout("poll timeout", request=request)
        self.handler = fail_poll
        with self.assertRaises(acl.OCRACLParseError) as error:
            self.parse()
        self.assertEqual(error.exception.code, "timeout")
        self.assertEqual([r.method for r in self.requests], ["POST", "GET", "GET", "GET"])
        self.assertEqual(self.circuit.failures, 1)

    def test_fallback_requires_confirmed_terminal_cancellation(self):
        for status, identity, safe in (
            ("cancelled", "limits-test", True),
            ("running", "limits-test", False),
            ("cancelled", "another-operation", False),
        ):
            self.requests.clear()
            def handler(request):
                if request.method == "GET":
                    raise httpx.ReadTimeout("poll timeout", request=request)
                if request.method == "DELETE":
                    return httpx.Response(200, json={
                        "contract_version": "1", "operation_id": identity,
                        "status": status,
                    })
            self.handler = handler
            with patch.dict("os.environ", {"PAPERLESS_OCR_ERROR_POLICY": "legacy_fallback"}):
                with self.assertRaises(acl.OCRACLParseError) as error:
                    self.parse()
            self.assertEqual(error.exception.fallback_safe, safe)
            self.assertEqual([r.method for r in self.requests], ["POST", "GET", "GET", "GET", "DELETE"])

    def test_lost_submission_response_never_authorizes_local_fallback(self):
        def handler(request):
            raise httpx.ReadTimeout("lost POST response", request=request)
        self.handler = handler
        with patch.dict("os.environ", {"PAPERLESS_OCR_ERROR_POLICY": "legacy_fallback"}):
            with self.assertRaises(acl.OCRACLParseError) as error:
                self.parse()
        self.assertFalse(error.exception.fallback_safe)
        self.assertEqual([r.method for r in self.requests], ["POST", "POST", "POST"])

    def test_real_probe_after_cooldown_can_close_the_endpoint(self):
        now = [0.0]
        self.circuit.clock = lambda: now[0]
        self.handler = lambda request: httpx.Response(503, json={"code": "ENGINE_UNAVAILABLE"})
        for _ in range(5):
            with self.assertRaises(acl.OCRACLParseError):
                self.parse()
        self.handler = None
        with self.assertRaises(acl.OCRACLParseError):
            self.parse()
        now[0] = 60
        self.parse()
        self.assertEqual(self.circuit.state, "CLOSED")
        self.assertEqual([r.method for r in self.requests[-2:]], ["POST", "GET"])
