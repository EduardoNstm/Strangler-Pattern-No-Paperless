"""Validate the resolved current OCR + SEARCH runtime composition, without secrets."""
# ruff: noqa: INP001, T201

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "docker/compose/docker-compose.ocr-poc-integration.yml"
OVERLAY = BASE.with_name("docker-compose.search-integration.yml")
PERMISSIONS = {
    "search:read",
    "search:index",
    "search:delete",
    "search:suggest",
    "search:similar",
    "search:inspect",
    "search:rebuild",
}


class ValidationError(Exception):
    """Controlled diagnostics that never include configuration values."""


def require(condition, message):
    if not condition:
        raise ValidationError(message)


def command(arguments, *, env=None):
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
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValidationError("Docker command unavailable or timed out.") from None
    if result.returncode:
        missing = re.search(r"required variable ([A-Z][A-Z0-9_]*)", result.stderr)
        if missing:
            raise ValidationError(f"Required variable missing: {missing[1]}.")
        raise ValidationError(
            "Docker command failed. Check env files, paths, images and Docker access.",
        )
    return result.stdout


def compose_arguments(
    env_files=(),
    *,
    build=False,
    prebuilt=False,
    tls=False,
    observability=False,
):
    require(not (build and prebuilt), "Choose source build or prebuilt images.")
    args = ["docker", "compose"]
    for path in env_files:
        args.extend(["--env-file", str(Path(path).resolve())])
    args.extend(["-f", str(BASE), "-f", str(OVERLAY)])
    overlays = (
        (build, BASE.with_name("docker-compose.search-build.yml")),
        (prebuilt, BASE.with_name("docker-compose.prebuilt.yml")),
        (tls, BASE.with_name("docker-compose.search-tls.yml")),
        (observability, ROOT / "prototype/observability/docker-compose.yml"),
    )
    for enabled, path in overlays:
        if enabled:
            args.extend(["-f", str(path)])
    return args


def revision_image(reference):
    return bool(
        re.search(r"@sha256:[0-9a-f]{64}$", reference)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", reference)
        or re.search(r":(?:git-)?[0-9a-f]{40}$", reference),
    )


def valid_token(value):
    return (
        isinstance(value, str)
        and 32 <= len(value) <= 512
        and re.fullmatch(r"[A-Za-z0-9._~+/-]+={0,2}", value) is not None
    )


def positive(value, name):
    number = float(value)
    require(math.isfinite(number) and number > 0, f"Invalid positive limit: {name}.")
    return number


def persistent(model, service_name, target):
    service = model["services"][service_name]
    mounts = [v for v in service.get("volumes", []) if v["target"] == target]
    require(len(mounts) == 1, f"Missing persistent storage: {service_name}.")
    mount = mounts[0]
    require(
        mount["type"] == "volume" and not mount.get("read_only"),
        f"Storage must be a writable named volume: {service_name}.",
    )
    key = mount["source"]
    definition = model.get("volumes", {}).get(key, {})
    require(
        definition.get("name") and not definition.get("external"),
        f"Storage must be owned by this composition: {service_name}.",
    )
    return key, definition["name"]


def healthy_dependency(service, dependency):
    require(
        service.get("depends_on", {}).get(dependency, {}).get("condition")
        == "service_healthy",
        f"Missing healthy startup dependency: {dependency}.",
    )


def validate(model, original=None):
    services = model["services"]
    require(
        {"paperless", "broker", "db", "ocr-mock", "search-service", "search-backend"}
        <= set(services),
        "Missing current OCR/SEARCH infrastructure services.",
    )
    paperless, search = services["paperless"], services["search-service"]
    ocr, backend = services["ocr-mock"], services["search-backend"]
    environment, search_env = paperless["environment"], search["environment"]
    token = environment.get("PAPERLESS_SEARCH_SERVICE_TOKEN", "")
    require(
        valid_token(token),
        "SEARCH requires a valid nonempty M2M Bearer token.",
    )
    ocr_token = ocr["environment"].get("OCR_MOCK_DEV_TOKEN", "")
    require(ocr_token and token != ocr_token, "SEARCH and OCR require distinct tokens.")
    require(
        environment.get("PAPERLESS_OCR_ACL_API_TOKEN") == ocr_token,
        "Paperless OCR token does not match its service.",
    )
    registry = json.loads(search_env.get("SEARCH_SERVICE_CREDENTIALS", "{}"))
    require(isinstance(registry, dict) and registry, "Missing SEARCH M2M registry.")
    entries = list(registry.values())
    require(
        all(isinstance(entry, dict) for entry in entries),
        "Invalid SEARCH M2M registry entries.",
    )
    require(
        all(
            re.fullmatch(r"[a-z][a-z0-9-]{0,62}", identity)
            and set(entry) == {"token", "permissions"}
            and valid_token(entry["token"])
            and isinstance(entry["permissions"], list)
            and set(entry["permissions"]) <= PERMISSIONS
            for identity, entry in registry.items()
        ),
        "Invalid SEARCH M2M identity, token or permissions.",
    )
    require(
        len({entry.get("token") for entry in entries}) == len(entries)
        and all(entry.get("token") != ocr_token for entry in entries),
        "Registry tokens must be unique and distinct from OCR.",
    )
    require(
        any(
            entry.get("token") == token
            and set(entry.get("permissions", [])) >= PERMISSIONS
            for entry in entries
        ),
        "SEARCH registry must authorize the Paperless token for read/index/delete.",
    )
    require(
        environment.get("PAPERLESS_SEARCH_SERVICE_URL") == "http://search-service:8000",
        "Paperless must use internal SEARCH DNS and port 8000.",
    )
    require(
        environment.get("PAPERLESS_OCR_ACL_ENDPOINT") == "http://ocr-mock:8080",
        "Paperless must use internal OCR DNS.",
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
        value = positive(environment[name], name)
        if "SHADOW" in name:
            require(value <= 2, f"Shadow timeout exceeds Paperless limit: {name}.")
    sample = float(environment["PAPERLESS_SEARCH_SHADOW_SAMPLE_RATE"])
    require(math.isfinite(sample) and 0 <= sample <= 1, "Invalid SEARCH sample rate.")
    require(
        revision_image(search.get("image", "")),
        "SEARCH image needs a full revision tag or digest.",
    )
    require(search_env.get("SEARCH_PORT") == "8000", "Invalid internal SEARCH port.")
    require(
        search_env.get("SEARCH_HOST") == "0.0.0.0",
        "SEARCH must listen on its service network.",
    )
    require(
        not any(name.startswith(("OCR_", "PAPERLESS_OCR_")) for name in search_env),
        "OCR settings must not be passed to SEARCH.",
    )
    require(
        str(backend.get("image", "")).split(":")[-1] != "latest",
        "OpenSearch must use an explicit compatible version or digest.",
    )
    url = search_env.get("SEARCH_OPENSEARCH_URL")
    require(
        url in {"http://search-backend:9200", "https://search-backend:9200"},
        "SEARCH must use the bundled OpenSearch internal DNS and port.",
    )
    backend_env = backend["environment"]
    backend_health = " ".join(backend.get("healthcheck", {}).get("test", []))
    if url.startswith("https:"):
        require(
            backend_env.get("DISABLE_SECURITY_PLUGIN") == "false",
            "TLS requires OpenSearch security enabled.",
        )
        for name in ("SEARCH_OPENSEARCH_USERNAME", "SEARCH_OPENSEARCH_PASSWORD"):
            require(
                search_env.get(name) and search_env[name] == backend_env.get(name),
                "TLS backend credentials must match its authenticated readiness probe.",
            )
        ca = search_env.get("SEARCH_OPENSEARCH_CA_CERTS")
        require(
            ca
            and any(
                v["target"] == ca and v.get("read_only")
                for v in search.get("volumes", [])
            ),
            "TLS requires a mounted read-only CA bundle.",
        )
        require(
            "--cacert" in backend_health
            and "--user" in backend_health
            and "https://search-backend:9200" in backend_health,
            "TLS readiness must validate CA, hostname and backend authentication.",
        )
    else:
        require(
            backend_env.get("DISABLE_SECURITY_PLUGIN") == "true",
            "HTTP development backend requires explicit security-plugin configuration.",
        )
    require(
        not re.search(r"(?:--insecure|(?:^|\s)-k(?:\s|$))", backend_health)
        and not any(
            "VERIFY" in key and str(value).lower() in {"0", "false", "no"}
            for key, value in search_env.items()
        ),
        "Certificate validation must never be disabled.",
    )
    for name in (
        "paperless",
        "broker",
        "db",
        "ocr-mock",
        "search-service",
        "search-backend",
    ):
        service = services[name]
        health = service.get("healthcheck", {})
        require(
            health.get("test") and not health.get("disable"),
            f"Missing health check: {name}.",
        )
        if name != "paperless":
            require(
                not service.get("ports"),
                f"Unnecessary host port publication: {name}.",
            )
            require(
                set(service["networks"]) == {"ocr-poc-integration"},
                f"Backend must stay internal: {name}.",
            )
    require(
        "/health/ready" in " ".join(search["healthcheck"]["test"]),
        "SEARCH must probe backend readiness.",
    )
    require(
        "wait_for_status=yellow" in backend_health,
        "OpenSearch must wait for an operational cluster.",
    )
    require(
        model["networks"]["ocr-poc-integration"].get("internal"),
        "The service network must be internal.",
    )
    ports = paperless.get("ports", [])
    require(
        len(ports) == 1
        and ports[0].get("host_ip") == "127.0.0.1"
        and ports[0].get("target") == 8000,
        "Only the loopback Paperless UI may be published.",
    )
    healthy_dependency(search, "search-backend")
    for name in ("broker", "db", "ocr-mock", "search-service"):
        healthy_dependency(paperless, name)
    storage = [
        persistent(model, name, target)
        for name, target in (
            ("db", "/var/lib/postgresql/data"),
            ("paperless", "/usr/src/paperless/data"),
            ("paperless", "/usr/src/paperless/media"),
            ("paperless", "/usr/src/paperless/export"),
            ("paperless", "/usr/src/paperless/consume"),
            ("ocr-mock", "/var/lib/ocr"),
            ("search-backend", "/usr/share/opensearch/data"),
        )
    ]
    require(
        len(set(storage)) == len(storage)
        and len({name for _, name in storage}) == len(storage),
        "Persistent stores must use distinct volumes.",
    )
    private = {storage[-2][0], storage[-1][0]}
    for name, service in services.items():
        if name not in {"ocr-mock", "search-backend"}:
            require(
                not any(v.get("source") in private for v in service.get("volumes", [])),
                "OCR jobs and search indexes must remain private.",
            )
    for name in ("ocr-mock", "search-service", "search-backend"):
        for limit in ("cpus", "mem_limit", "pids_limit"):
            positive(services[name].get(limit, 0), f"{name}/{limit}")
    ocr_env = ocr["environment"]
    require(
        ocr_env.get("OCR_MOCK_DATA_DIR") == "/var/lib/ocr",
        "OCR must use its private persistent store.",
    )
    require(
        ocr.get("read_only") and ocr.get("init"),
        "OCR requires read-only root and child reaping.",
    )
    require(
        ocr.get("deploy", {}).get("replicas", 1) == 1,
        "OCR SQLite supports one coordinator.",
    )
    require(
        "OCR_ENGINE" not in ocr_env,
        "Select OCR engine in the image/build, not runtime env.",
    )
    for name in (
        "OCR_MOCK_MAX_DOCUMENT_BYTES",
        "OCR_MOCK_MAX_WORKERS",
        "OCR_MOCK_MAX_HTTP_CONNECTIONS",
        "OCR_MOCK_MAX_ARTIFACT_BYTES",
        "OCR_MOCK_MAX_TEXT_BYTES",
        "OCR_MOCK_MAX_RETAINED_JOBS",
        "OCR_MOCK_MAX_RETAINED_BYTES",
        "OCR_ENGINE_MAX_IMAGE_PIXELS",
        "OCR_ENGINE_TIMEOUT_SECONDS",
        "OCR_MOCK_UPLOAD_TIMEOUT_SECONDS",
        "OCR_MOCK_RETENTION_SECONDS",
        "OCR_MOCK_CLEANUP_INTERVAL_SECONDS",
        "OCR_MOCK_SHUTDOWN_SECONDS",
    ):
        positive(ocr_env.get(name, 0), name)
    queue = float(ocr_env.get("OCR_MOCK_MAX_QUEUE", -1))
    require(
        math.isfinite(queue) and queue >= 0 and queue.is_integer(),
        "OCR queue must be a nonnegative integer.",
    )
    reservation = (
        int(ocr_env["OCR_MOCK_MAX_DOCUMENT_BYTES"])
        + int(ocr_env["OCR_MOCK_MAX_ARTIFACT_BYTES"])
        + 6 * int(ocr_env["OCR_MOCK_MAX_TEXT_BYTES"])
        + 2 * 65536
    )
    require(
        int(ocr_env["OCR_MOCK_MAX_RETAINED_BYTES"]) >= reservation,
        "OCR storage limit must admit one worst-case result.",
    )
    require(
        ocr_env["OCR_MOCK_MAX_DOCUMENT_BYTES"]
        == environment["PAPERLESS_OCR_ACL_MAX_DOCUMENT_BYTES"],
        "OCR service and ACL upload limits must match.",
    )


def validate_paths(model):
    """Compose resolves relative build/bind paths against BASE.parent, not cwd."""
    for name, service in model["services"].items():
        build = service.get("build")
        if name in {"paperless", "ocr-mock"} and not build:
            require(
                revision_image(service.get("image", "")),
                f"Prebuilt image needs a full revision or digest: {name}.",
            )
        if build:
            context = Path(build["context"])
            require(
                context.is_absolute() and context.is_dir(),
                f"Build context unavailable: {name}.",
            )
            require(
                (context / build.get("dockerfile", "Dockerfile")).is_file(),
                f"Dockerfile unavailable: {name}.",
            )
            if name == "ocr-mock":
                require(
                    build.get("args", {}).get("OCR_ENGINE") in {"mock", "tesseract"},
                    "Invalid OCR engine build selection.",
                )
                revision = build.get("labels", {}).get(
                    "org.opencontainers.image.revision",
                    "",
                )
                require(
                    re.fullmatch(r"[a-f0-9]{40}", revision),
                    "OCR build requires a full revision label.",
                )
                repository = context.parents[1]
                result = subprocess.run(
                    [
                        "git",
                        "-c",
                        f"safe.directory={repository.as_posix()}",
                        "-C",
                        str(repository),
                        "rev-parse",
                        "HEAD",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
                require(
                    result.returncode == 0 and result.stdout.strip() == revision,
                    "OCR checkout does not match the declared build revision.",
                )
            if name == "paperless":
                revision = build.get("args", {}).get("PAPERLESS_REVISION", "")
                require(re.fullmatch(r"[a-f0-9]{40}", revision), "Paperless build requires a full revision.")
                result = subprocess.run(["git", "-C", str(context), "rev-parse", "HEAD"], capture_output=True, text=True, check=False, timeout=10)
                require(result.returncode == 0 and result.stdout.strip() == revision, "Paperless checkout does not match the declared build revision.")
            if name == "search-service":
                revision = build.get("labels", {}).get(
                    "org.opencontainers.image.revision",
                    "",
                )
                require(
                    re.fullmatch(r"[0-9a-f]{40}", revision),
                    "SEARCH build requires a full revision label.",
                )
                require(
                    service["image"].endswith(":" + revision)
                    or service["image"].endswith(":git-" + revision),
                    "SEARCH build tag and revision must match.",
                )
                result = subprocess.run(
                    [
                        "git",
                        "-c",
                        f"safe.directory={context.as_posix()}",
                        "-C",
                        str(context),
                        "rev-parse",
                        "HEAD",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
                require(
                    result.returncode == 0 and result.stdout.strip() == revision,
                    "SEARCH checkout does not match the declared build revision.",
                )
        for mount in service.get("volumes", []):
            if mount["type"] == "bind":
                if (
                    name == "cadvisor"
                    and Path("/.dockerenv").exists()
                    and mount["source"]
                    in {"/", "/var/run", "/sys", "/var/lib/docker"}
                ):
                    continue
                require(
                    Path(mount["source"]).exists(),
                    f"Bind source unavailable: {name}.",
                )
    build = model["services"]["paperless"].get("build")
    if build:
        contexts = build.get("additional_contexts", {})
        if isinstance(contexts, list):
            contexts = dict(item.split("=", 1) for item in contexts)
        acl = Path(contexts.get("ocr_acl", "__missing__"))
        require(
            (acl / "pyproject.toml").is_file()
            and (acl / "src/paperless_ocr_acl/parser.py").is_file(),
            "OCR ACL build context unavailable.",
        )


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Compatibility with the Bash wrapper's historical boolean argument.
    if arguments[:1] in (["true"], ["false"]):
        arguments[:1] = ["--check-images"] if arguments[0] == "true" else []
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", action="append", required=True)
    parser.add_argument("--check-images", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--build", action="store_true")
    group.add_argument("--prebuilt", action="store_true")
    parser.add_argument("--tls", action="store_true")
    parser.add_argument("--observability", action="store_true")
    args = parser.parse_args(arguments)
    compose = compose_arguments(
        args.env_file,
        build=args.build,
        prebuilt=args.prebuilt,
        tls=args.tls,
        observability=args.observability,
    )
    model = json.loads(command([*compose, "config", "--format", "json"]))
    validate(model)
    validate_paths(model)
    print(
        "[PASS] Current backend, private persistence, M2M, resource limits, readiness, network and resolved paths.",
    )
    if args.check_images:
        command(["docker", "info", "--format", "{{.ServerVersion}}"])
        for name, service in model["services"].items():
            command(["docker", "image", "inspect", "-f", "{{.Id}}", service["image"]])
            print(f"[PASS] Local image available for {name}.")
    print(
        "[INFO] Config validation does not prove integrated operation; run test_service_composition.py.",
    )


if __name__ == "__main__":
    try:
        main()
    except (
        ValidationError,
        ValueError,
        KeyError,
        TypeError,
        OSError,
        subprocess.TimeoutExpired,
    ) as error:
        message = (
            str(error)
            if isinstance(error, ValidationError)
            else "Invalid resolved Compose structure or unavailable paths."
        )
        print(f"[FAIL] {message}", file=sys.stderr)
        raise SystemExit(2) from None
