"""Readiness and installed-distribution checks shared by local runs and CI."""

import asyncio
import importlib.metadata
import json
import os
import py_compile
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from opensearchpy import (
    AsyncOpenSearch,
    AuthenticationException,
    AuthorizationException,
    OpenSearchException,
    SSLError,
)


async def wait_for_opensearch() -> None:
    url = os.environ["OPENSEARCH_TEST_URL"]
    username = os.environ["OPENSEARCH_TEST_USERNAME"]
    password = os.environ["OPENSEARCH_TEST_PASSWORD"]
    ca = Path(os.environ["OPENSEARCH_TEST_CA_CERTS"])
    deadline = monotonic() + 180
    while not await asyncio.to_thread(ca.is_file):
        if monotonic() >= deadline:
            raise SystemExit("OpenSearch test CA was not created within 180 seconds.")
        await asyncio.sleep(1)
    client = AsyncOpenSearch(
        hosts=[url],
        http_auth=(username, password),
        verify_certs=True,
        ca_certs=str(ca),
        timeout=3,
        max_retries=0,
    )
    try:
        while monotonic() < deadline:
            try:
                result: dict[str, Any] = await client.cluster.health(
                    params={"wait_for_status": "yellow"}
                )
                if result["status"] in {"green", "yellow"} and not result["timed_out"]:
                    print("Disposable OpenSearch is ready with authenticated, verified TLS.")
                    return
            except AuthenticationException, AuthorizationException, SSLError:
                raise
            except OpenSearchException:
                pass
            await asyncio.sleep(1)
    finally:
        await client.close()
    raise SystemExit("OpenSearch did not become ready within 180 seconds. Check service logs.")


def check_package() -> None:
    import tomllib

    project = Path(__file__).resolve().parents[1]
    metadata = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
    version = metadata["project"]["version"]
    wheel = project / "dist" / f"search_service-{version}-py3-none-any.whl"
    sdist = project / "dist" / f"search_service-{version}.tar.gz"
    assert wheel.is_file() and sdist.is_file(), "Wheel and source distribution are required."
    with tempfile.TemporaryDirectory(prefix="search-package-") as directory:
        environment = Path(directory) / "venv"
        subprocess.run(["uv", "venv", "--python", sys.executable, str(environment)], check=True)
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        requirements = Path(directory) / "requirements.txt"
        subprocess.run(
            [
                "uv",
                "export",
                "--locked",
                "--no-dev",
                "--no-emit-project",
                "--format",
                "requirements-txt",
                "--output-file",
                str(requirements),
            ],
            cwd=project,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(
            ["uv", "pip", "sync", "--python", str(python), "--require-hashes", str(requirements)],
            check=True,
        )
        subprocess.run(
            ["uv", "pip", "install", "--python", str(python), "--no-deps", str(wheel)],
            check=True,
        )
        subprocess.run(
            [str(python), "-I", str(Path(__file__).resolve()), "distribution", version],
            cwd=directory,
            check=True,
        )
        check_installed_runtime(environment, Path(directory))
    print("Wheel, sdist, console entry point, HTTP startup and authentication are valid.")


def check_distribution(version: str) -> None:
    distribution = importlib.metadata.distribution("search-service")
    assert distribution.version == version
    entrypoint = next(
        entry for entry in distribution.entry_points if entry.name == "search-service"
    )
    assert entrypoint.value == "search_service.__main__:main"
    assert callable(entrypoint.load())
    assert distribution.files
    for file in distribution.files:
        if file.suffix == ".py":
            py_compile.compile(str(distribution.locate_file(file)), doraise=True)


def check_installed_runtime(environment: Path, directory: Path) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    token = "infra02-package-test-token-0000000000"
    variables = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("SEARCH_", "OTEL_", "PYTHONPATH"))
    }
    variables.update(
        SEARCH_ENVIRONMENT="test",
        SEARCH_HOST="127.0.0.1",
        SEARCH_PORT=str(port),
        SEARCH_OPENSEARCH_URL="http://127.0.0.1:1",
        SEARCH_OPENSEARCH_TIMEOUT_SECONDS="0.1",
        SEARCH_OPENSEARCH_MAX_RETRIES="0",
        SEARCH_SERVICE_CREDENTIALS=json.dumps(
            {"package-test": {"token": token, "permissions": []}}
        ),
    )
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    code = (
        "from importlib.metadata import distribution\n"
        "entrypoint = next(entry for entry in distribution('search-service').entry_points "
        "if entry.name == 'search-service')\n"
        "entrypoint.load()()\n"
    )
    with (directory / "runtime.log").open("w+", encoding="utf-8") as log:
        process = subprocess.Popen(
            [str(python), "-I", "-c", code], cwd=directory, env=variables, stdout=log, stderr=log
        )
        try:
            deadline = monotonic() + 30
            while monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("Installed console entry point exited during startup.")
                try:
                    with urlopen(f"http://127.0.0.1:{port}/health/live", timeout=1) as response:
                        assert response.status == 200
                    break
                except URLError:
                    sleep(0.1)
            else:
                raise RuntimeError("Installed distribution did not start within 30 seconds.")
            for headers, expected in [({}, 401), ({"Authorization": f"Bearer {token}"}, 403)]:
                request = Request(
                    f"http://127.0.0.1:{port}/internal/v1/search", data=b"{}", headers=headers
                )
                try:
                    with urlopen(request, timeout=2):
                        raise AssertionError("Unauthorized search unexpectedly succeeded.")
                except HTTPError as error:
                    assert error.code == expected
        except BaseException:
            log.seek(0)
            print(log.read(), file=sys.stderr)
            raise
        finally:
            if os.name == "nt" and process.poll() is None:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
            elif process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    if sys.argv[1:] == ["wait"]:
        asyncio.run(wait_for_opensearch())
    elif sys.argv[1:] == ["package"]:
        check_package()
    elif len(sys.argv) == 3 and sys.argv[1] == "distribution":
        check_distribution(sys.argv[2])
    else:
        raise SystemExit("Usage: check-search.py [wait|package]")
