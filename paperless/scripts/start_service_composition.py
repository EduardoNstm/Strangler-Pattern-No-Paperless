"""Build/start the paperless integration using explicitly selected env files."""

# ruff: noqa: INP001, T201
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import check_search_compose as checks
from release_manifest import IMAGE_VARIABLES
from release_manifest import load_manifest
from release_manifest import verify_local_images


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", action="append", required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--build", action="store_true")
    group.add_argument("--prebuilt", action="store_true")
    parser.add_argument("--tls", action="store_true")
    parser.add_argument("--observability", action="store_true")
    parser.add_argument("--release-manifest", type=Path)
    parser.add_argument("--wait-timeout", type=int, default=600)
    args = parser.parse_args(argv)
    if args.release_manifest and not args.prebuilt:
        parser.error("--release-manifest requires --prebuilt")
    manifest = (
        load_manifest(args.release_manifest, checks.ROOT)
        if args.release_manifest else None
    )
    environment = os.environ.copy()
    if manifest:
        environment.update({
            variable: manifest["images"][service]
            for service, variable in IMAGE_VARIABLES.items()
        })
    compose = checks.compose_arguments(
        args.env_file,
        build=args.build,
        prebuilt=args.prebuilt,
        tls=args.tls,
        observability=args.observability,
    )
    if manifest:
        verify_local_images(manifest, checks.command)
    with TemporaryDirectory(prefix="paperless-release-") as directory:
        if manifest:
            overlay = Path(directory) / "images.json"
            # Pin dependencies as well as our services. The prebuilt overlay
            # removes builds; pull_policy prevents mutable tag substitution.
            services = CORE_RUNTIME_SERVICES.copy()
            if args.observability:
                services.update(manifest["images"])
            overlay.write_text(json.dumps({
                "services": {
                    name: {"image": manifest["images"][name], "pull_policy": "never"}
                    for name in services
                },
            }), encoding="utf-8")
            compose.extend(["-f", str(overlay)])
        return start(compose, args, environment)


CORE_RUNTIME_SERVICES = {
    "paperless", "broker", "db", "ocr-mock", "search-service", "search-backend",
}


def start(compose, args, environment):
    model = json.loads(
        checks.command([*compose, "config", "--format", "json"], env=environment),
    )
    checks.validate(model)
    checks.validate_paths(model)
    checks.command(["docker", "info", "--format", "{{.ServerVersion}}"])
    if args.build:
        # Build logs can contain dependency URLs; Compose receives no secrets as
        # build arguments. Runtime credentials are only interpolated at startup.
        result = subprocess.run(
            [*compose, "build", "paperless", "ocr-mock", "search-service"],
            cwd=checks.ROOT,
            check=False,
            env=environment,
        )
        if result.returncode:
            return result.returncode
    result = subprocess.run(
        [
            *compose,
            "up",
            "-d",
            "--no-build",
            "--wait",
            "--wait-timeout",
            str(args.wait_timeout),
        ],
        cwd=checks.ROOT,
        check=False,
        env=environment,
    )
    if result.returncode:
        return result.returncode
    print("[PASS] Services started; UI binding:")
    print(
        checks.command([*compose, "port", "paperless", "8000"], env=environment).strip(),
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (checks.ValidationError, OSError, ValueError) as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        raise SystemExit(2) from None
