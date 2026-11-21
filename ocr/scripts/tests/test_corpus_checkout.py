"""Binary corpus round trips through Git with Windows/Linux checkout settings."""

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path("services/ocr-mock/tests/fixtures")


@unittest.skipUnless(shutil.which("git"), "Git is required for checkout regressions")
class CorpusCheckoutTests(unittest.TestCase):
    def test_binary_bytes_survive_add_and_checkout_with_each_autocrlf_mode(self):
        entries = json.loads((ROOT / FIXTURES / "manifest.json").read_text("utf-8"))[
            "fixtures"
        ]
        payloads = {
            FIXTURES / e["file"]: (ROOT / FIXTURES / e["file"]).read_bytes()
            for e in entries
        }
        # Unknown future fixture formats and PDFs without binary-looking bytes
        # must keep both original CRLF and bare LF, even on `git add`.
        payloads[FIXTURES / "future.fixture"] = b"fixture\r\noriginal\nbytes\r\n"
        for extension in (
            "pdf",
            "png",
            "jpg",
            "jpeg",
            "gif",
            "tif",
            "tiff",
            "webp",
            "bmp",
            "ico",
            "bin",
        ):
            payloads[Path("documents") / f"sample.{extension}"] = b"ascii\nbytes\r\n"

        for autocrlf in ("true", "input", "false"):
            with (
                self.subTest(autocrlf=autocrlf),
                tempfile.TemporaryDirectory(prefix="ocr-corpus-checkout-") as directory,
            ):
                repo = Path(directory) / "repo"
                repo.mkdir()

                def git(*args, autocrlf=autocrlf, repo=repo):
                    return subprocess.check_output(
                        [
                            "git",
                            "-c",
                            f"core.autocrlf={autocrlf}",
                            "-c",
                            "core.safecrlf=false",
                            "-c",
                            "core.attributesFile=",
                            *args,
                        ],
                        cwd=repo,
                        stderr=subprocess.PIPE,
                    )

                git("init", "--quiet")
                shutil.copyfile(ROOT / ".gitattributes", repo / ".gitattributes")
                for path, payload in payloads.items():
                    (repo / path).parent.mkdir(parents=True, exist_ok=True)
                    (repo / path).write_bytes(payload)
                git("add", ".")
                checkout = Path(directory) / "checkout"
                git(
                    "checkout-index",
                    "--all",
                    "--force",
                    f"--prefix={checkout.as_posix()}/",
                )
                for path, payload in payloads.items():
                    with self.subTest(file=path.as_posix()):
                        self.assertEqual(git("show", f":{path.as_posix()}"), payload)
                        self.assertEqual((checkout / path).read_bytes(), payload)
                for entry in entries:
                    self.assertEqual(
                        hashlib.sha256(
                            (checkout / FIXTURES / entry["file"]).read_bytes()
                        ).hexdigest(),
                        entry["input_sha256"],
                    )


if __name__ == "__main__":
    unittest.main()
