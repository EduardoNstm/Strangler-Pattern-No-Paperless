"""Read-only checks for the resolved INFRA-01 Compose model."""
# ruff: noqa: INP001, T201

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "docker/compose/docker-compose.ocr-poc-integration.yml"
OVERLAY = ROOT / "docker/compose/docker-compose.search-integration.yml"


class ValidationError(Exception):
    """Controlled diagnostics that never include configuration values."""


def require(condition, message):
    if not condition:
        raise ValidationError(message)


def command(arguments):
    try:
        result = subprocess.run(
            arguments,
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValidationError("Docker command unavailable or timed out.") from None
    if result.returncode:
        # Compose errors can echo interpolated values. Only expose the missing
        # variable name emitted by a required-variable interpolation failure.
        missing = re.search(r"required variable ([A-Z][A-Z0-9_]*)", result.stderr)
        if missing:
            raise ValidationError(f"Required variable missing: {missing[1]}.")
        raise ValidationError(
            "Docker command failed. Check env files, required variables, image availability and Docker access.",
        )
    return result.stdout


def validate(model, original):
    services = model["services"]
    expected = {"paperless", "broker", "db", "ocr-mock", "search-service"}
    require(
        set(services) == expected,
        "Unexpected or missing services in consolidated OCR + SEARCH Compose.",
    )
    paperless = services["paperless"]
    search = services["search-service"]
    environment = paperless["environment"]
    token = environment.get("PAPERLESS_SEARCH_SERVICE_TOKEN", "")
    require(
        not token or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token),
        "SEARCH Bearer token is invalid.",
    )
    require(
        token != services["ocr-mock"]["environment"]["OCR_MOCK_DEV_TOKEN"],
        "SEARCH and OCR require distinct tokens.",
    )
    require(
        environment["PAPERLESS_SEARCH_SERVICE_URL"] == "http://search-service:8000",
        "Paperless must use internal SEARCH DNS and port 8000.",
    )
    require(
        environment["PAPERLESS_SEARCH_MODE"] in {"legacy", "shadow", "external"},
        "Invalid PAPERLESS_SEARCH_MODE.",
    )
    for name in (
        "PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED",
        "PAPERLESS_SEARCH_LEGACY_INDEX_WRITES_ENABLED",
        "PAPERLESS_SEARCH_SHADOW_COMPARISON_ENABLED",
    ):
        require(
            environment[name].lower()
            in {"true", "false", "yes", "no", "1", "0", "on", "off"},
            f"Invalid boolean setting: {name}.",
        )
    for name in (
        "PAPERLESS_SEARCH_SERVICE_CONNECT_TIMEOUT",
        "PAPERLESS_SEARCH_SERVICE_TIMEOUT",
        "PAPERLESS_SEARCH_SHADOW_TIMEOUT",
        "PAPERLESS_SEARCH_SHADOW_CONNECT_TIMEOUT",
    ):
        value = float(environment[name])
        require(math.isfinite(value) and value > 0, f"Invalid timeout setting: {name}.")
        if "SHADOW" in name:
            require(value <= 2, f"Shadow timeout exceeds PAPERLESS-08 limit: {name}.")
    sample = float(environment["PAPERLESS_SEARCH_SHADOW_SAMPLE_RATE"])
    require(
        math.isfinite(sample) and 0 <= sample <= 1,
        "Invalid SEARCH shadow sample rate.",
    )

    # Rebuilding the inherited Dockerfile supplies the current SEARCH source
    # alongside the independent OCR ACL context.
    require(
        paperless.get("build") == original["services"]["paperless"].get("build"),
        "The inherited Paperless/OCR source build changed.",
    )
    require(
        paperless.get("depends_on")
        == original["services"]["paperless"].get("depends_on"),
        "SEARCH must preserve Paperless startup dependencies.",
    )
    for name in ("broker", "db", "ocr-mock"):
        require(
            services[name] == original["services"][name],
            f"Existing OCR infrastructure changed: {name}.",
        )
    for field in ("volumes", "networks", "ports"):
        require(
            paperless.get(field) == original["services"]["paperless"].get(field),
            f"Paperless {field} changed.",
        )
    for name, value in original["services"]["paperless"]["environment"].items():
        require(
            environment.get(name) == value,
            "An existing Paperless/OCR environment setting changed.",
        )
    for name, value in original.get("volumes", {}).items():
        require(
            model["volumes"].get(name) == value,
            "An existing persistent volume changed.",
        )

    require(not search.get("ports"), "SEARCH must have no host port publication.")
    require(not search.get("build"), "SEARCH requires a prebuilt image.")
    require(search.get("restart") == "unless-stopped", "Missing SEARCH restart policy.")
    health = search.get("healthcheck", {})
    require(
        health.get("test") and not health.get("disable"),
        "Missing SEARCH health check.",
    )
    require(
        "/health/ready" in " ".join(search["healthcheck"]["test"]),
        "SEARCH must probe readiness.",
    )
    require(
        search["environment"].get("SEARCH_PORT") == "8000",
        "SEARCH must listen on internal port 8000.",
    )
    require(
        not search.get("depends_on"),
        "SEARCH scaffold must start independently of OCR and Paperless.",
    )
    require(
        set(search["networks"]) == {"ocr-poc-integration"},
        "SEARCH must join the existing internal Paperless network.",
    )
    require(
        model["networks"]["ocr-poc-integration"].get("internal"),
        "The service network must be internal.",
    )
    require(
        model.get("volumes") == original.get("volumes"),
        "Scaffold integration must preserve existing volumes.",
    )
    search_env = search["environment"]
    require(
        not any(name.startswith(("OCR_", "PAPERLESS_OCR_")) for name in search_env),
        "OCR settings must not be passed to SEARCH.",
    )
    require(
        not token or token not in search_env.values(),
        "Django credentials must not be passed to the unauthenticated SEARCH scaffold.",
    )
    require(
        environment["PAPERLESS_SEARCH_MODE"] == "legacy",
        "Shadow/external require the real SEARCH API and SEARCH-03/07 configuration contract.",
    )
    require(
        environment["PAPERLESS_SEARCH_EXTERNAL_INDEXING_ENABLED"].lower()
        in {"false", "no", "0", "off"},
        "External indexing requires the real SEARCH API and SEARCH-03/07 configuration contract.",
    )


def main():
    check_images = sys.argv[1] == "true"
    compose = ["docker", "compose", *sys.argv[2:], "-f", str(BASE)]
    command([*compose, "-f", str(OVERLAY), "config", "--quiet"])
    original = json.loads(command([*compose, "config", "--format", "json"]))
    model = json.loads(
        command([*compose, "-f", str(OVERLAY), "config", "--format", "json"]),
    )
    validate(model, original)
    print(
        "[PASS] Compose configuration, internal network, existing volumes, health checks, legacy settings and OCR compatibility.",
    )
    if check_images:
        command(["docker", "info", "--format", "{{.ServerVersion}}"])
        for name, service in model["services"].items():
            # Paperless and OCR are built by the inherited Compose definition.
            if not service.get("build"):
                reference = service["image"]
                command(["docker", "image", "inspect", "-f", "{{.Id}}", reference])
                print(f"[PASS] Local image available for {name}.")
    print(
        "[INFO] SEARCH-01 is a health-only scaffold. Search API, M2M authentication, indexing backend and index persistence await SEARCH-03/07.",
    )


if __name__ == "__main__":
    try:
        main()
    except (ValidationError, ValueError, KeyError, TypeError):
        error = sys.exception()
        message = (
            str(error)
            if isinstance(error, ValidationError)
            else "Invalid resolved Compose structure or numeric configuration."
        )
        print(f"[FAIL] {message}", file=sys.stderr)
        raise SystemExit(2) from None
