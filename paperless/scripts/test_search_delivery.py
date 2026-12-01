"""Run real async SEARCH acceptance without accessing any other repository."""
# ruff: noqa: INP001

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import uuid
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-build",
        action="store_true",
        help="Use an existing test image",
    )
    parser.add_argument(
        "--search-image",
        help="Explicit SEARCH image revision or digest",
    )
    parser.add_argument(
        "--latest-composition-image",
        action="store_true",
        help="Use SEARCH built by the most recent private composition runner",
    )
    parser.add_argument("--test-image", help="Existing test runtime revision or digest")
    parser.add_argument("--test", help="Run one test function by its exact name")
    parser.add_argument(
        "--ingestion-regressions",
        action="store_true",
        help="Run local/remote ingestion, versions and real OCR reprocessing in the Linux runtime",
    )
    parser.add_argument(
        "--filesystem-regressions",
        action="store_true",
        help="Run file persistence, administrator and changed API regressions on Linux",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--infra-only",
        action="store_true",
        help="Check service health only; no functional acceptance",
    )
    mode.add_argument(
        "--probe-only",
        action="store_true",
        help="Audit the selected image contract without running worker acceptance",
    )
    args = parser.parse_args()
    if args.ingestion_regressions:
        os.environ["SEARCH_INGESTION_REGRESSIONS"] = "1"
    if args.filesystem_regressions:
        os.environ["SEARCH_FILESYSTEM_REGRESSIONS"] = "1"
    if args.test:
        if not re.fullmatch(r"test_[a-z_]+", args.test):
            parser.error("Select an exact test function name.")
        os.environ["SEARCH_DELIVERY_TEST_FILTER"] = args.test
    if args.latest_composition_image:
        if args.search_image:
            parser.error(
                "Select either an explicit image or the latest composition image.",
            )
        candidates = list((ROOT / "tmp/.private-composition").glob("*.env"))
        if not candidates:
            parser.error("No private composition build is available.")
        image = None
        for candidate in sorted(
            candidates,
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        ):
            values = dotenv_values(candidate)
            project = values.get("PAPERLESS_OCR_POC_PROJECT_NAME", "")
            reference = values.get("SEARCH_SERVICE_IMAGE", "")
            if re.fullmatch(r"composition-[a-f0-9]{20}", project) and re.fullmatch(
                re.escape(project) + r"-search:git-[a-f0-9]{40}",
                reference,
            ):
                image = reference
                break
        if image is None:
            parser.error("The selected environment is not a private runner build.")
        args.search_image = image
    if args.search_image:
        os.environ["SEARCH_SERVICE_IMAGE"] = args.search_image
    if args.test_image:
        os.environ["PAPERLESS_SEARCH_DELIVERY_TEST_IMAGE"] = args.test_image
    image_reference = os.environ.get("SEARCH_SERVICE_IMAGE")
    if not image_reference:
        parser.error(
            "Set SEARCH_SERVICE_IMAGE explicitly; no image is selected automatically.",
        )
    reports = ROOT / "tmp/search-delivery"
    reports.mkdir(parents=True, exist_ok=True)
    metadata: dict = {"reference": image_reference, "functional_acceptance": "not run"}

    def save_metadata() -> None:
        (reports / "selected-image.json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    save_metadata()

    compose = [
        "docker",
        "compose",
        "-p",
        "paperless-delivery-" + uuid.uuid4().hex[:10],
        "-f",
        str(ROOT / "docker/compose/docker-compose.search-delivery-tests.yml"),
    ]
    try:
        inspected = json.loads(
            subprocess.check_output(
                ["docker", "image", "inspect", image_reference],
                cwd=ROOT,
            ),
        )[0]
        metadata.update(
            {
                "reference": image_reference,
                "image_id": inspected["Id"],
                "repo_digests": inspected.get("RepoDigests", []),
                "created": inspected.get("Created"),
                "labels": {
                    key: value
                    for key, value in (
                        inspected.get("Config", {}).get("Labels") or {}
                    ).items()
                    if key == "org.opencontainers.image.revision"
                    and re.fullmatch(r"[a-f0-9]{40}", value)
                },
            },
        )
        save_metadata()
        if not args.no_build and not args.infra_only:
            subprocess.run([*compose, "build", "tests"], cwd=ROOT, check=True)
        subprocess.run(
            [
                *compose,
                "up",
                "-d",
                "--wait",
                "--wait-timeout",
                "240",
                "db",
                "broker",
                "search-backend",
                "search-service",
            ],
            cwd=ROOT,
            check=True,
        )
        if args.infra_only:
            metadata["infrastructure"] = "healthy"
            save_metadata()
            print("Infrastructure healthy; functional acceptance was not run.")  # noqa: T201
            return 0
        probe = subprocess.run(
            [
                *compose,
                "run",
                "--rm",
                "--no-deps",
                "--entrypoint",
                "python",
                "tests",
                "scripts/probe_search_delivery_contract.py",
                "--url",
                "http://search-service:8000",
                "--output",
                "/reports/contract.json",
            ],
            cwd=ROOT,
            check=False,
        )
        if probe.returncode:
            metadata["functional_acceptance"] = (
                "BLOQUEADO — imagem SEARCH compatível indisponível"
            )
            metadata["contract_probe"] = "failed"
            save_metadata()
            print("BLOQUEADO — imagem SEARCH compatível indisponível")  # noqa: T201
            return 3
        if args.probe_only:
            metadata["contract_probe"] = "passed"
            save_metadata()
            print("Contract probe passed; functional acceptance was not run.")  # noqa: T201
            return 0
        result = subprocess.run(
            [*compose, "run", "--rm", "--no-deps", "tests"],
            cwd=ROOT,
            check=False,
        ).returncode
        metadata["contract_probe"] = "passed"
        metadata["functional_acceptance"] = "passed" if result == 0 else "failed"
        save_metadata()
        return result
    except subprocess.CalledProcessError as error:
        return error.returncode
    finally:
        # Raw service output may contain documents or third-party exception
        # bodies. CI retains only typed contract results and test outcomes.
        # The project name is random and owned exclusively by this invocation.
        subprocess.run(
            [*compose, "down", "--volumes", "--remove-orphans"],
            cwd=ROOT,
            check=False,
        )


if __name__ == "__main__":
    raise SystemExit(main())
