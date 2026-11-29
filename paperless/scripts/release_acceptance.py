"""Build pinned sources and require real composition, OCR, SEARCH and browser acceptance."""

# ruff: noqa: INP001, T201

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from release_manifest import write_manifest
from source_fingerprint import fingerprint

ROOT = Path(__file__).resolve().parents[1]


def execute(command, *, env=None, timeout=3600):
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if result.returncode:
        # Child output may contain registry credentials. Public summaries use
        # categories only; each runner owns its sanitized test artifacts.
        raise RuntimeError("ACCEPTANCE_COMMAND_FAILED")
    return result.stdout


def dependency(name, directory):
    path = directory / name
    url = os.environ.get(name.upper() + "_CI_REPOSITORY_URL", "")
    revision = os.environ.get(name.upper() + "_CI_REVISION", "")
    parsed = urlsplit(url)
    if (
        not re.fullmatch(r"[a-f0-9]{40}", revision)
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError("PINNED_DEPENDENCY_REQUIRED_" + name.upper())
    server = os.environ.get("CI_SERVER_URL")
    if server and parsed.hostname != urlsplit(server).hostname:
        raise RuntimeError("DEPENDENCY_HOST_MISMATCH")
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    token = env.get("CI_JOB_TOKEN")
    if token:
        authorization = base64.b64encode(("gitlab-ci-token:" + token).encode()).decode()
        env.update(
            GIT_CONFIG_COUNT="2",
            GIT_CONFIG_KEY_0="http." + url + ".extraHeader",
            GIT_CONFIG_VALUE_0="Authorization: Basic " + authorization,
            GIT_CONFIG_KEY_1="credential.helper",
            GIT_CONFIG_VALUE_1="",
        )
    execute(
        ["git", "clone", "--no-checkout", "--filter=blob:none", url, str(path)],
        env=env,
    )
    execute(["git", "-C", str(path), "checkout", "--detach", revision], env=env)
    if execute(["git", "-C", str(path), "rev-parse", "HEAD"]).strip() != revision:
        raise RuntimeError("DEPENDENCY_REVISION_MISMATCH")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ocr-repo", type=Path)
    parser.add_argument("--search-repo", type=Path)
    parser.add_argument("--export-images", action="store_true")
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=ROOT / "tmp/test-results/release",
    )
    args = parser.parse_args(argv)
    run = args.reports_dir.resolve() / ("run-" + uuid4().hex)
    run.mkdir(parents=True)
    summary = {"status": "failed", "passed": [], "exit_code": 1}
    try:
        checkouts = ROOT / ".ci" / ("acceptance-" + uuid4().hex)
        checkouts.mkdir(parents=True)
        roots = {
            "paperless": ROOT,
            "ocr-mock": args.ocr_repo.resolve()
            if args.ocr_repo
            else dependency("ocr", checkouts),
            "search-service": args.search_repo.resolve()
            if args.search_repo
            else dependency("search", checkouts),
        }
        expected = {}
        for name, root in roots.items():
            print("Acceptance source: " + name, flush=True)
            expected[name] = fingerprint(root)
        revision = execute(
            ["git", "-C", str(roots["search-service"]), "rev-parse", "HEAD"],
        ).strip()
        composition = run / "composition"
        print("Acceptance: real service composition", flush=True)
        execute(
            [
                sys.executable,
                "scripts/test_service_composition.py",
                "--build",
                "--observability",
                "--ocr-engine",
                "tesseract",
                "--ocr-repo",
                str(roots["ocr-mock"]),
                "--search-repo",
                str(roots["search-service"]),
                "--search-revision",
                revision,
                "--search-image",
                "acceptance-search:git-" + revision,
                "--reports-dir",
                str(composition),
            ],
        )
        reports = list(composition.glob("run-*/summary.json"))
        if len(reports) != 1:
            raise RuntimeError("COMPOSITION_REPORT_MISSING")
        result = json.loads(reports[0].read_text(encoding="utf-8"))
        if result.get("exit_code") != 0 or not result.get(
            "integrated_operation_proven",
        ):
            raise RuntimeError("COMPOSITION_NOT_PROVEN")
        if "runtime_alert_firing_and_recovery" not in result.get("passed", []):
            raise RuntimeError("RUNTIME_ALERT_CYCLE_NOT_PROVEN")
        images = result["images"]
        for name, digest in expected.items():
            identity = json.loads(
                execute(["docker", "image", "inspect", images[name]]),
            )[0]
            if (
                identity["Config"].get("Labels", {}).get("io.lilly.source-sha256")
                != digest
            ):
                raise RuntimeError("IMAGE_SOURCE_MISMATCH_" + name.upper())
        summary.update(source_sha256=expected, images=images)
        summary["passed"].append("real_composition_and_source_identity")
        common = [
            "--paperless-image",
            images["paperless"],
            "--ocr-image",
            images["ocr-mock"],
            "--search-image",
            images["search-service"],
            "--backend-image",
            images["search-backend"],
            "--ocr-kind",
            "real",
        ]
        for runner, folder in [("search_e2e.py", "e2e"), ("search_ui.py", "ui")]:
            execute(
                [
                    sys.executable,
                    "scripts/" + runner,
                    *common,
                    "--reports-dir",
                    str(run / folder),
                ],
            )
            reports = list((run / folder).glob("run-*/summary.json"))
            if len(reports) != 1:
                raise RuntimeError("FUNCTIONAL_REPORT_MISSING")
            functional = json.loads(reports[0].read_text(encoding="utf-8"))
            if functional.get("exit_code") != 0 or functional.get("blockers"):
                raise RuntimeError("FUNCTIONAL_ACCEPTANCE_FAILED")
            summary["passed"].append(folder)
        execute(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--entrypoint",
                "/bin/promtool",
                "--workdir",
                "/rules",
                "--volume",
                str(ROOT / "prototype/observability/config") + ":/rules:ro",
                images["prometheus"],
                "test",
                "rules",
                "alerts.test.yml",
            ],
        )
        summary["passed"].append("alert_rules_firing_and_recovery")
        summary.update(status="passed", exit_code=0)
        write_manifest(run / "release-manifest.json", summary)
        if args.export_images:
            execute(
                [
                    "docker", "image", "save", "--output", str(run / "images.tar"),
                    *sorted(set(images.values())),
                ],
                timeout=1800,
            )
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        subprocess.TimeoutExpired,
    ) as error:
        summary.update(status="failed", exit_code=1)
        # An incomplete export or later failure must not leave a promotable
        # manifest behind merely because the earlier tests had passed.
        (run / "release-manifest.json").unlink(missing_ok=True)
        summary["failure"] = (
            str(error) if isinstance(error, RuntimeError) else type(error).__name__
        )
        for report in [
            *run.glob("composition/run-*/summary.json"),
            *run.glob("e2e/run-*/summary.json"),
            *run.glob("ui/run-*/summary.json"),
        ]:
            try:
                failed = json.loads(report.read_text(encoding="utf-8"))
                code = failed.get("failure", "")
                if not code and failed.get("blockers"):
                    code = str(failed["blockers"][0]).split(":")[0]
                if re.fullmatch(r"[A-Z][A-Z0-9_:]{0,99}", code):
                    summary["cause"] = code
            except (OSError, ValueError, TypeError):
                pass
    finally:
        (run / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n",
            encoding="utf-8",
        )
    details = " ".join(
        f"{k}={summary[k]}" for k in ("failure", "cause") if summary.get(k)
    )
    print(
        "Release acceptance: "
        + summary["status"]
        + (" (" + details + ")" if details else ""),
    )
    return summary["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
