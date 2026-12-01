"""Shadow calls reuse actual ACL transport/limits with no parser invocation."""

import unittest
import asyncio
from unittest.mock import patch
import test_acl_limits as limits

acl = limits.acl

comparison = acl._comparison_module


class ComparisonTests(unittest.TestCase):
    setUp = limits.ACLLimitsTests.setUp
    respond = limits.ACLLimitsTests.respond
    artifact_response = limits.ACLLimitsTests.artifact_response

    def test_independent_identity_deadline_artifact_cleanup_and_no_parser_write(self):
        with patch.object(acl.ACLDocumentParser, "parse", side_effect=AssertionError("canonical parser called")):
            with comparison.compare_ocr(self.source, "application/pdf", timeout_seconds=2,
                                        temp_root=self.base) as result:
                self.assertEqual(result.text, self.result["text"])
                self.assertEqual(result.page_count, 2)
                self.assertEqual(result.archive_path.read_bytes(), self.output)
                self.assertNotIn(result.text, repr(result))
                archive = result.archive_path
                first_key = result.operation_key
                self.assertTrue(first_key.startswith("shadow-"))
                self.assertEqual(self.requests[0].headers["Idempotency-Key"], first_key)
            self.assertFalse(archive.exists())
            with comparison.compare_ocr(self.source, "application/pdf", produce_archive=False) as result:
                self.assertNotEqual(result.operation_key, first_key)
                self.assertIsNone(result.archive_path)

    def test_explicit_identity_is_stable_and_valid_trace_is_propagated(self):
        parent = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
        with comparison.compare_ocr(self.source, "application/pdf", operation_key="shadow-retry",
                                    correlation_id="shadow-correlation", traceparent=parent,
                                    produce_archive=False):
            pass
        for request in self.requests:
            self.assertEqual(request.headers["Idempotency-Key"], "shadow-retry")
            self.assertEqual(request.headers["traceparent"], parent)

    def test_failure_and_caller_exception_clean_temporary_files(self):
        import httpx
        self.handler = lambda request: httpx.Response(400, json={"code": "INVALID_OPTIONS"})
        with self.assertRaises(acl.OCRACLParseError):
            with comparison.compare_ocr(self.source, "application/pdf", temp_root=self.base):
                self.fail("failed comparison yielded")
        self.assertFalse(list(self.base.glob("ocr-shadow-*")))
        self.handler = None
        with self.assertRaisesRegex(RuntimeError, "caller"):
            with comparison.compare_ocr(self.source, "application/pdf", temp_root=self.base):
                raise RuntimeError("caller")
        self.assertFalse(list(self.base.glob("ocr-shadow-*")))

    def test_invalid_limits_identity_and_options_fail_without_traffic(self):
        for options in ({"timeout_seconds": float("nan")}, {"language": "x\nsecret"},
                        {"correlation_id": "Bearer secret"}, {"produce_archive": 1}):
            with self.assertRaises(acl.OCRACLParseError):
                with comparison.compare_ocr(self.source, "application/pdf", **options):
                    self.fail("invalid comparison yielded")
        self.assertEqual(self.requests, [])

    def test_own_timeout_does_not_resubmit_accepted_operation_and_cleans_scratch(self):
        import httpx
        class Stalled(httpx.AsyncByteStream):
            async def __aiter__(self):
                await asyncio.Event().wait()
                yield b""
        def stall(request):
            if request.method == "GET":
                return httpx.Response(200, stream=Stalled())
        self.handler = stall
        with self.assertRaises(acl.OCRACLParseError) as error:
            with comparison.compare_ocr(self.source, "application/pdf", timeout_seconds=.05,
                                        temp_root=self.base):
                self.fail("stalled comparison yielded")
        self.assertEqual(error.exception.code, "timeout")
        self.assertEqual([r.method for r in self.requests], ["POST", "GET"])
        self.assertFalse(list(self.base.glob("ocr-shadow-*")))
