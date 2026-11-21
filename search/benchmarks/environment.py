"""Own a disposable authenticated TLS backend and a loopback SEARCH source runtime.

No external target, existing index, volume, production credential or old SEARCH image is used.
The Docker label and exact container ID are checked again before removal.
"""

import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, TextIO
from uuid import uuid4

from benchmarks.config import BenchmarkError, Config, validate_target

ROOT = Path(__file__).resolve().parents[1]
BACKEND_IMAGE = "opensearchproject/opensearch:3.2.0"
OWNER_LABEL = "search.benchmark.run"


def docker(*arguments: str, timeout: float = 60) -> str:
    executable = shutil.which("docker")
    if executable is None:
        raise BenchmarkError("Docker executable was not found.")
    try:
        # Argument lists contain fixed commands, validated settings and generated resource IDs.
        result = subprocess.run(  # noqa: S603 -- No shell or command string interpolation.
            [executable, *arguments], capture_output=True, text=True, timeout=timeout, check=False
        )
    except OSError, subprocess.TimeoutExpired:
        raise BenchmarkError("Docker command unavailable or timed out.") from None
    if result.returncode:
        # Neither Docker diagnostics nor command arguments are safe to export verbatim.
        raise BenchmarkError("Docker command failed; check Docker availability and the test image.")
    return result.stdout.strip()


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


class DisposableEnvironment:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.run_id = uuid4().hex
        self.index = f"bench-search-{self.run_id}"
        self.name = f"bench-search-{self.run_id}"
        self.container_id: str | None = None
        self.process: subprocess.Popen[str] | None = None
        self.state: tempfile.TemporaryDirectory[str] | None = None
        self.log: TextIO | None = None
        self.url = ""
        self.backend_url = ""
        self.ca = Path()
        self.token = secrets.token_urlsafe(32)
        self.metadata: dict[str, Any] = {}
        self.cleanup_status: dict[str, Any] = {"deployment_removed": False}

    def start(self) -> None:
        if shutil.which("docker") is None or sys.version_info[:2] != (3, 14):
            raise BenchmarkError(
                "Docker and the locked Python 3.14 development environment are required."
            )
        info = json.loads(docker("info", "--format", "{{json .}}"))
        image = json.loads(docker("image", "inspect", BACKEND_IMAGE))[0]
        if self.config.profile == "large" and info.get("MemTotal", 0) < 8 * 1024**3:
            raise BenchmarkError("The large profile requires at least 8 GiB available to Docker.")
        self.state = tempfile.TemporaryDirectory(prefix="search-benchmark-")
        state_path = Path(self.state.name)
        if os.name != "nt":
            state_path.chmod(0o777)  # The container writes only its disposable public CA here.
        self.ca = state_path / "ca.pem"
        backend_port = free_port()
        self.backend_url = f"https://127.0.0.1:{backend_port}"
        self.url = f"http://127.0.0.1:{free_port()}"
        validate_target(self.url, self.token, owned=True, index=self.index, run_id=self.run_id)
        password = secrets.token_urlsafe(28) + "aA8!"
        # No persistent volumes. Reuse the existing integration-test TLS startup script.
        self.container_id = docker(
            "create",
            "--name",
            self.name,
            "--label",
            f"{OWNER_LABEL}={self.run_id}",
            "--publish",
            f"127.0.0.1:{backend_port}:9200",
            "--memory",
            f"{self.config.backend_memory_mb}m",
            "--cpus",
            str(self.config.backend_cpus),
            "--env",
            "OPENSEARCH_JAVA_OPTS=-Xms512m -Xmx512m",
            "--env",
            f"OPENSEARCH_INITIAL_ADMIN_PASSWORD={password}",
            "--env",
            "OPENSEARCH_TEST_STATE_DIR=/test-state",
            "--mount",
            f"type=bind,source={ROOT / 'scripts/start-test-opensearch.sh'},"
            "target=/test-start.sh,readonly",
            "--mount",
            f"type=bind,source={state_path},target=/test-state",
            "--entrypoint",
            "bash",
            BACKEND_IMAGE,
            "/test-start.sh",
        )
        docker("start", self.container_id)
        git_executable = shutil.which("git")
        if git_executable is None:
            raise BenchmarkError("Git executable was not found.")
        revision = subprocess.run(  # noqa: S603 -- Fixed Git arguments, resolved executable.
            [git_executable, "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        dirty = subprocess.run(  # noqa: S603 -- Fixed Git arguments, resolved executable.
            [git_executable, "status", "--porcelain"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.metadata = {
            "search_revision": revision,
            "working_tree_dirty": bool(dirty),
            "search_image": None,
            "search_runtime": "local source via python -m search_service",
            "python_version": platform.python_version(),
            "os": platform.system(),
            "environment_class": self.config.environment_class,
            "logical_cpus": os.cpu_count(),
            "docker_version": info.get("ServerVersion"),
            "docker_cpus": info.get("NCPU"),
            "docker_memory_bytes": info.get("MemTotal"),
            "backend_image": BACKEND_IMAGE,
            "backend_image_id": image["Id"],
            "backend_memory_limit_bytes": self.config.backend_memory_mb * 1024**2,
            "backend_cpu_limit": self.config.backend_cpus,
            "owned_containers": 1,
            "index": self.index,
            "service_cpu_memory": {"available": False, "reason": "No process sampler configured."},
        }
        self._password = password

    def start_service(self) -> None:
        if self.state is None:
            raise BenchmarkError("Disposable backend must be created before starting SEARCH.")
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("SEARCH_", "OTEL_", "PYTHONPATH"))
            and key.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
        }
        env.update(
            SEARCH_ENVIRONMENT="test",
            SEARCH_HOST="127.0.0.1",
            SEARCH_PORT=self.url.rsplit(":", 1)[1],
            SEARCH_LOG_LEVEL="WARNING",
            SEARCH_OPENSEARCH_URL=self.backend_url,
            SEARCH_OPENSEARCH_INDEX=self.index,
            SEARCH_OPENSEARCH_USERNAME="admin",
            SEARCH_OPENSEARCH_PASSWORD=self._password,
            SEARCH_OPENSEARCH_CA_CERTS=str(self.ca),
            SEARCH_OPENSEARCH_MAX_RETRIES="0",
            SEARCH_OPENSEARCH_TIMEOUT_SECONDS=str(self.config.timeout_seconds),
            SEARCH_SERVICE_CREDENTIALS=json.dumps(
                {
                    "benchmark": {
                        "token": self.token,
                        "permissions": ["search:read", "search:index", "search:delete"],
                    }
                }
            ),
            PYTHONPATH=str(ROOT / "src"),
            OTEL_TRACES_EXPORTER="none",
        )
        if self.config.embedding_model_path:
            env["SEARCH_EMBEDDING_MODEL_PATH"] = str(self.config.embedding_model_path.resolve())
        self.log = (Path(self.state.name) / "service.log").open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "search_service"],
            cwd=self.state.name,
            env=env,
            stdout=self.log,
            stderr=self.log,
            text=True,
        )

    @property
    def backend_password(self) -> str:
        return self._password

    def snapshot(self, phase: str) -> dict[str, Any]:
        if self.container_id is None:
            return {"phase": phase, "available": False}
        try:
            sample = json.loads(
                docker(
                    "stats", "--no-stream", "--format", "{{json .}}", self.container_id, timeout=15
                )
            )
            return {
                "phase": phase,
                "available": True,
                "cpu_percent": sample["CPUPerc"],
                "memory_usage": sample["MemUsage"],
                "memory_percent": sample["MemPerc"],
            }
        except BenchmarkError, ValueError, KeyError:
            return {"phase": phase, "available": False, "reason": "Docker stats unavailable."}

    def close(self) -> None:
        errors = []
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
            self.cleanup_status["service_stopped"] = self.process.poll() is not None
        if self.log is not None:
            self.log.close()
        if self.container_id is not None:
            try:
                owned = json.loads(docker("inspect", self.container_id))[0]
                if (
                    owned["Id"] != self.container_id
                    or owned["Config"]["Labels"].get(OWNER_LABEL) != self.run_id
                    or owned["Name"] != f"/{self.name}"
                ):
                    raise BenchmarkError("Container ownership mismatch; cleanup refused.")
                docker("rm", "--force", self.container_id)
                remaining = docker(
                    "ps", "--all", "--quiet", "--filter", f"label={OWNER_LABEL}={self.run_id}"
                )
                if remaining:
                    raise BenchmarkError("Owned container removal was not confirmed.")
                self.cleanup_status["container_removed"] = True
            except BenchmarkError, ValueError, KeyError:
                errors.append("Owned container cleanup failed.")
        if self.state is not None:
            try:
                self.state.cleanup()
                self.cleanup_status["temporary_files_removed"] = True
            except OSError:
                errors.append("Temporary benchmark files could not be removed.")
        self.cleanup_status["deployment_removed"] = not errors
        if errors:
            raise BenchmarkError(" ".join(errors))
