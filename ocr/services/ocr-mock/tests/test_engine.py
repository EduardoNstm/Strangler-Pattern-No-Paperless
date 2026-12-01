"""Fast engine regressions: subprocesses are simulated, no OCR installation needed."""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine


class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory(prefix="test-engine-")
        self.addCleanup(self.scratch.cleanup)
        self.base = Path(self.scratch.name)
        self.commands = []
        self.directories = []
        self.final_text = "Digital page\fScanned page"
        self.sidecar_text = "[OCR skipped on page(s) 1]\fScanned page"
        self.pages = b"Pages:          2\n"
        self.input_bytes = None
        self.addCleanup(patch.stopall)
        patch.object(engine.tempfile, "tempdir", str(self.base)).start()
        patch.object(engine, "ENGINE", "tesseract").start()
        patch.object(engine.shutil, "which", side_effect=lambda name: name).start()
        self.run = patch.object(
            engine, "_run_command", side_effect=self.simulate
        ).start()

    def simulate(self, command, **kwargs):
        self.commands.append(command)
        self.assertFalse(kwargs.get("shell", False))
        self.assertGreater(kwargs["timeout"], 0)
        self.assertLessEqual(kwargs["timeout"], engine.OCR_TIMEOUT_SECONDS)
        stdout = b""
        if command[0] == sys.executable:
            try:
                engine._achatar_transparencia(Path(command[-1]))
            except OSError:
                return subprocess.CompletedProcess(command, 22, b"", b"")
        elif command[0] == "tesseract":
            stdout = (
                b'List of available languages in "/private/tessdata" (2):\neng\npor\n'
            )
        elif command[0] == "ocrmypdf":
            source, output = map(Path, command[-2:])
            self.assertTrue(source.is_relative_to(self.base))
            self.assertTrue(output.is_relative_to(self.base))
            self.directories.append(source.parent)
            self.input_bytes = source.read_bytes()
            output.write_bytes(engine.PDF_MOCK)
            Path(command[command.index("--sidecar") + 1]).write_text(
                self.sidecar_text, encoding="utf-8"
            )
        elif command[0] == "pdftotext":
            Path(command[-1]).write_text(self.final_text, encoding="utf-8")
        elif command[0] == "pdfinfo":
            stdout = self.pages
        else:
            self.fail(f"Unexpected command: {command[0]}")
        return subprocess.CompletedProcess(command, 0, stdout, b"private stderr")

    def assert_cleaned(self):
        self.assertTrue(self.directories)
        self.assertTrue(all(not path.exists() for path in self.directories))

    def test_final_pdf_includes_digital_and_scanned_text(self):
        result = engine.processar(b"source document", "application/pdf", "por+eng")
        self.assertEqual(result.text, "Digital page\fScanned page")
        self.assertEqual(result.page_count, 2)
        self.assertEqual(result.sha256, hashlib.sha256(result.pdf).hexdigest())
        command = next(c for c in self.commands if c[0] == "ocrmypdf")
        self.assertIn("--skip-text", command)
        self.assertEqual(command[command.index("--language") + 1], "por+eng")
        self.assertEqual(command[command.index("--output-type") + 1], "pdf")
        self.assert_cleaned()

    def test_digital_pdf_uses_extracted_text_instead_of_skipped_sidecar(self):
        self.final_text = "Original digital text"
        self.sidecar_text = "[OCR skipped on page(s) 1-2]"
        self.assertEqual(
            engine.processar(b"pdf", "application/pdf", "eng").text, self.final_text
        )

    def test_file_input_remains_unchanged_after_native_engine_scratch_cleanup(self):
        source = self.base / "durable-input"
        source.write_bytes(b"durable document")
        result = engine.processar(source, "application/pdf", "eng")
        self.assertEqual(result.text, self.final_text)
        self.assertEqual(source.read_bytes(), b"durable document")
        self.assertEqual(self.input_bytes, b"durable document")
        self.assert_cleaned()

    def test_empty_final_text_is_valid_and_does_not_use_sidecar(self):
        self.final_text = " \n\f "
        self.assertEqual(engine.processar(b"pdf", "application/pdf", "eng").text, "")
        self.assert_cleaned()

    def test_complete_sidecar_is_fallback_when_extraction_fails(self):
        self.sidecar_text = "Recognized scan\fSecond scan"
        original = self.simulate

        def run(command, **kwargs):
            if command[0] == "pdftotext":
                return subprocess.CompletedProcess(command, 1, b"", b"sensitive")
            return original(command, **kwargs)

        self.run.side_effect = run
        self.assertEqual(
            engine.processar(b"pdf", "application/pdf", "eng").text, self.sidecar_text
        )

    def test_missing_extractor_accepts_complete_or_empty_sidecar(self):
        with patch.object(
            engine.shutil,
            "which",
            side_effect=lambda name: None if name == "pdftotext" else name,
        ):
            for text in ("Recognized scan", ""):
                with self.subTest(text=text):
                    self.sidecar_text = text
                    self.assertEqual(
                        engine.processar(b"pdf", "application/pdf", "eng").text, text
                    )

    def test_skipped_sidecar_is_never_returned_as_partial_document_text(self):
        for text in (
            "[OCR skipped on page 1]",
            "Scan first\f[OCR skipped on page(s) 2-3]\fScan last",
            "[OCR skipped on page(s) 1]\fScan last",
        ):
            with (
                self.subTest(text=text),
                patch.object(
                    engine.shutil,
                    "which",
                    side_effect=lambda name: None if name == "pdftotext" else name,
                ),
            ):
                self.sidecar_text = text
                with self.assertRaises(engine.EngineError) as error:
                    engine.processar(b"pdf", "application/pdf", "eng")
                self.assertEqual(error.exception.code, "engine_unavailable")
        self.assert_cleaned()

    def test_unavailable_language_is_checked_before_ocr(self):
        with self.assertRaises(engine.EngineError) as error:
            engine.processar(b"pdf", "application/pdf", "eng+deu")
        self.assertEqual(error.exception.code, "language_unavailable")
        self.assertEqual([c[0] for c in self.commands], ["tesseract"])

    def test_required_tools_unavailable(self):
        for tool in ("ocrmypdf", "tesseract", "pdfinfo"):
            with (
                self.subTest(tool=tool),
                patch.object(
                    engine.shutil,
                    "which",
                    side_effect=lambda name, tool=tool: None if name == tool else name,
                ),
            ):
                with self.assertRaises(engine.EngineError) as error:
                    engine.processar(b"pdf", "application/pdf", "eng")
                self.assertEqual(error.exception.code, "engine_unavailable")

    def test_exit_codes_do_not_classify_internal_failures_as_invalid_input(self):
        for status, code in (
            (2, "input_invalid"),
            (8, "input_invalid"),
            (3, "engine_unavailable"),
            (1, "engine_failed"),
            (4, "engine_failed"),
            (5, "engine_failed"),
            (7, "engine_failed"),
            (15, "engine_failed"),
        ):
            original = self.simulate

            def run(command, status=status, original=original, **kwargs):
                result = original(command, **kwargs)
                return (
                    subprocess.CompletedProcess(
                        command, status, b"", b"private /tmp/document"
                    )
                    if command[0] == "ocrmypdf"
                    else result
                )

            with self.subTest(status=status):
                self.run.side_effect = run
                with self.assertRaises(engine.EngineError) as error:
                    engine.processar(b"pdf", "application/pdf", "eng")
                self.assertEqual(error.exception.code, code)
                self.assertNotIn("private", str(error.exception))
                self.assert_cleaned()

    def test_subprocess_exceptions_are_classified_at_each_stage(self):
        for tool in ("tesseract", "ocrmypdf", "pdftotext", "pdfinfo"):
            for failure, code in (
                (FileNotFoundError("private path"), "engine_unavailable"),
                (subprocess.TimeoutExpired("secret", 120), "deadline_exceeded"),
            ):

                def run(command, tool=tool, failure=failure, **kwargs):
                    if command[0] == tool:
                        raise failure
                    return self.simulate(command, **kwargs)

                with self.subTest(tool=tool, failure=type(failure)):
                    self.run.side_effect = run
                    with self.assertRaises(engine.EngineError) as error:
                        engine.processar(b"pdf", "application/pdf", "eng")
                    self.assertEqual(error.exception.code, code)
                    self.assertTrue(all(not path.exists() for path in self.directories))

    def test_failed_language_listing_is_internal_failure(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, b"", b"private")
        self.run.side_effect = None
        with self.assertRaises(engine.EngineError) as error:
            engine.processar(b"pdf", "application/pdf", "eng")
        self.assertEqual(error.exception.code, "engine_failed")

    def test_unreadable_or_unknown_final_page_count_is_never_invented(self):
        for info in (
            b"Pages: 0\n",
            b"Pages: unknown\n",
            b"Pages: -1\n",
            b"no pages field",
        ):
            with self.subTest(info=info):
                self.pages = info
                with self.assertRaises(engine.EngineError) as error:
                    engine.processar(b"pdf", "application/pdf", "eng")
                self.assertEqual(error.exception.code, "engine_failed")
                self.assert_cleaned()

    def test_pdfinfo_failure_and_missing_output_are_internal_failures(self):
        for tool in ("pdfinfo", "ocrmypdf"):

            def run(command, tool=tool, **kwargs):
                result = self.simulate(command, **kwargs)
                if command[0] == tool:
                    if tool == "ocrmypdf":
                        Path(command[-1]).unlink()
                    else:
                        return subprocess.CompletedProcess(command, 1, b"", b"private")
                return result

            with self.subTest(tool=tool):
                self.run.side_effect = run
                with self.assertRaises(engine.EngineError) as error:
                    engine.processar(b"pdf", "application/pdf", "eng")
                self.assertEqual(error.exception.code, "engine_failed")
                self.assert_cleaned()

    def test_png_alpha_is_flattened_only_in_temporary_copy_and_jpeg_is_supported(self):
        from PIL import Image

        self.sidecar_text = "Image words"
        for mime, mode, color, fmt in (
            ("image/png", "RGBA", (255, 0, 0, 0), "PNG"),
            ("image/jpeg", "RGB", "white", "JPEG"),
        ):
            with self.subTest(mime=mime), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / (
                    "source.png" if fmt == "PNG" else "source.jpg"
                )
                Image.new(mode, (120, 80), color).save(source, fmt)
                original = source.read_bytes()
                engine.processar(original, mime, "eng")
                self.assertEqual(source.read_bytes(), original)
                with Image.open(io.BytesIO(self.input_bytes)) as normalized:
                    self.assertEqual(normalized.mode, "RGB")
                    self.assertEqual(normalized.getpixel((0, 0)), (255, 255, 255))
                command = next(c for c in reversed(self.commands) if c[0] == "ocrmypdf")
                self.assertIn("--image-dpi", command)
                self.assertNotIn("--skip-text", command)
                self.assert_cleaned()

    def test_mock_stays_deterministic_without_external_tools(self):
        with patch.object(engine, "ENGINE", "mock"):
            result = engine.processar(b"anything", "application/pdf", "eng")
        self.assertEqual(result.text, "OCR mock result")
        self.assertEqual(result.pdf, engine.PDF_MOCK)
        self.assertEqual(result.page_count, 1)
        self.assertEqual(result.sha256, hashlib.sha256(engine.PDF_MOCK).hexdigest())
        self.run.assert_not_called()

    def test_normalization_write_failure_is_internal_and_removes_temporary_copy(self):
        from PIL import Image

        png = io.BytesIO()
        Image.new("RGBA", (120, 80), (255, 0, 0, 0)).save(png, "PNG")
        with (
            patch.object(Image.Image, "save", side_effect=OSError("private disk path")),
            patch.object(
                engine, "_achatar_transparencia", wraps=engine._achatar_transparencia
            ) as normalize,
            self.assertRaises(engine.EngineError) as error,
        ):
            engine.processar(png.getvalue(), "image/png", "eng")
        self.assertEqual(error.exception.code, "engine_failed")
        self.assertFalse(normalize.call_args.args[0].parent.exists())


if __name__ == "__main__":
    unittest.main()
