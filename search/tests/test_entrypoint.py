import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI

from search_service.__main__ import main


def test_entrypoint_passes_validated_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEARCH_HOST", "0.0.0.0")
    monkeypatch.setenv("SEARCH_PORT", "8123")
    monkeypatch.setenv("SEARCH_LOG_LEVEL", "WARNING")
    monkeypatch.setenv("SEARCH_SHUTDOWN_TIMEOUT_SECONDS", "20")
    with (
        patch("search_service.__main__.configure_logging") as configure,
        patch("search_service.__main__.uvicorn.run") as run,
    ):
        main()
    configure.assert_called_once_with("WARNING")
    assert isinstance(run.call_args.args[0], FastAPI)
    assert run.call_args.kwargs == {
        "host": "0.0.0.0",
        "port": 8123,
        "log_config": None,
        "access_log": False,
        "server_header": False,
        "proxy_headers": False,
        "timeout_graceful_shutdown": 20,
        "timeout_keep_alive": 5,
    }


def test_invalid_configuration_exits_without_exposing_input() -> None:
    environment = os.environ.copy()
    environment["SEARCH_PORT"] = "password=private-value"
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-m", "search_service"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 2
    assert "Invalid configuration fields: port" in result.stdout
    assert "private-value" not in result.stdout + result.stderr
    assert "Traceback" not in result.stdout + result.stderr
