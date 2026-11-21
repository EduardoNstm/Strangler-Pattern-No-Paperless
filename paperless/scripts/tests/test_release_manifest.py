"""A deployable release must preserve acceptance, source identity and exact images."""

# ruff: noqa: INP001

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release_manifest as releases
from source_fingerprint import fingerprint


def accepted_summary():
    return {
        "status": "passed", "exit_code": 0,
        "passed": sorted(releases.REQUIRED_PROOFS),
        "source_sha256": {name: "a" * 64 for name in releases.SOURCE_SERVICES},
        "images": {
            name: "sha256:" + f"{number:064x}"
            for number, name in enumerate(sorted(releases.CORE_SERVICES), 1)
        },
    }


class ReleaseManifestTests(unittest.TestCase):
    def test_only_accepted_and_immutable_images_can_be_promoted(self):
        for failure in ("failed", "missing_proof", "mutable", "missing_service"):
            summary = accepted_summary()
            if failure == "failed":
                summary["exit_code"] = 1
            elif failure == "missing_proof":
                summary["passed"].remove("ui")
            elif failure == "mutable":
                summary["images"]["paperless"] = "paperless:latest"
            else:
                del summary["images"]["db"]
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "manifest.json"
                with self.assertRaises(ValueError):
                    releases.write_manifest(path, summary)
                self.assertFalse(path.exists())

    def test_manifest_never_copies_secrets_or_arbitrary_acceptance_output(self):
        summary = accepted_summary()
        summary["environment"] = {"TOKEN": "private-credential"}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "manifest.json"
            manifest = releases.write_manifest(path, summary)
            self.assertEqual(json.loads(path.read_text()), manifest)
            self.assertNotIn("private", path.read_text())
            self.assertNotIn("environment", manifest)

    def test_bind_mounted_source_must_match_the_accepted_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "checkout"
            root.mkdir()
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            code = root / "application.py"
            code.write_text("version = 1\n", encoding="utf-8")
            summary = accepted_summary()
            summary["source_sha256"]["paperless"] = fingerprint(root)
            path = Path(temp) / "release.json"
            releases.write_manifest(path, summary)
            self.assertEqual(releases.load_manifest(path, root)["version"], 1)
            code.write_text("version = 2\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "CHECKOUT_SOURCE_MISMATCH"):
                releases.load_manifest(path, root)

    def test_local_image_id_and_source_labels_are_both_required(self):
        with tempfile.TemporaryDirectory() as temp:
            manifest = releases.write_manifest(
                Path(temp) / "manifest.json", accepted_summary(),
            )
        metadata = {
            image: {"Id": image, "Config": {"Labels": {"io.lilly.source-sha256": "a" * 64}}}
            for image in manifest["images"].values()
        }

        def command(arguments):
            return json.dumps([metadata[arguments[-1]]])

        releases.verify_local_images(manifest, command)
        image = manifest["images"]["search-service"]
        original = copy.deepcopy(metadata[image])
        metadata[image]["Id"] = "sha256:" + "f" * 64
        with self.assertRaisesRegex(ValueError, "IMAGE_IDENTITY_MISMATCH"):
            releases.verify_local_images(manifest, command)
        metadata[image] = original
        metadata[image]["Config"]["Labels"] = None
        with self.assertRaisesRegex(ValueError, "IMAGE_SOURCE_MISMATCH"):
            releases.verify_local_images(manifest, command)


if __name__ == "__main__":
    unittest.main()
