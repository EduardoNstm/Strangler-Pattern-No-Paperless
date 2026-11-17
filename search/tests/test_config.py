from pathlib import Path

import pytest
from pydantic import ValidationError

from search_service.app import create_app
from search_service.config import Settings


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OPENSEARCH_URL", "ftp://localhost:9200"),
        ("OPENSEARCH_URL", "http://user:private-value@localhost:9200"),
        ("OPENSEARCH_URL", "http://localhost:9200/path"),
        ("OPENSEARCH_URL", "http://localhost:9200?token=private-value"),
        ("OPENSEARCH_INDEX", "UPPERCASE"),
        ("OPENSEARCH_INDEX", "documents,other"),
        ("OPENSEARCH_INDEX", "*"),
        ("OPENSEARCH_INDEX", "../documents"),
        ("OPENSEARCH_INDEX", ""),
        ("OPENSEARCH_TIMEOUT_SECONDS", "0"),
        ("OPENSEARCH_TIMEOUT_SECONDS", "inf"),
        ("OPENSEARCH_MAX_RETRIES", "-1"),
        ("OPENSEARCH_MAX_RETRIES", "6"),
        ("OPENSEARCH_CONFLICT_RETRIES", "-1"),
        ("READINESS_TIMEOUT_SECONDS", "0"),
        ("OPENSEARCH_USERNAME", "test-user"),
        ("OPENSEARCH_PASSWORD", "private-value"),
    ],
)
def test_invalid_opensearch_configuration_fails_safely(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(f"SEARCH_{name}", value)
    with pytest.raises(ValidationError) as captured:
        Settings()
    assert "private-value" not in str(captured.value)


def test_opensearch_configuration_from_existing_settings_system(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SEARCH_OPENSEARCH_URL", "https://search.internal:9200")
    monkeypatch.setenv("SEARCH_OPENSEARCH_INDEX", "custom-documents-v1")
    monkeypatch.setenv("SEARCH_OPENSEARCH_USERNAME", "service-user")
    monkeypatch.setenv("SEARCH_OPENSEARCH_PASSWORD", "private-value")
    monkeypatch.setenv("SEARCH_OPENSEARCH_TIMEOUT_SECONDS", "7.5")
    monkeypatch.setenv("SEARCH_OPENSEARCH_MAX_RETRIES", "1")
    settings = Settings()
    assert str(settings.opensearch_url) == "https://search.internal:9200/"
    assert settings.opensearch_index == "custom-documents-v1"
    assert settings.opensearch_timeout_seconds == 7.5
    assert settings.opensearch_max_retries == 1
    assert settings.opensearch_password is not None
    assert settings.opensearch_password.get_secret_value() == "private-value"
    assert "private-value" not in repr(settings)


def test_safe_defaults() -> None:
    settings = Settings()
    assert settings.service_name == "search-service"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.log_level == "INFO"


def test_environment_overrides_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "SEARCH_PORT=9000\nSEARCH_ENVIRONMENT=production\nSEARCH_VERSION=1.2.3\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SEARCH_PORT", "9001")
    monkeypatch.setenv("SEARCH_SERVICE_NAME", "search-test")
    monkeypatch.setenv("SEARCH_HOST", "0.0.0.0")
    monkeypatch.setenv("SEARCH_LOG_LEVEL", "debug")
    monkeypatch.setenv("SEARCH_SHUTDOWN_TIMEOUT_SECONDS", "25")
    monkeypatch.setenv("SEARCH_KEEP_ALIVE_TIMEOUT_SECONDS", "10")
    settings = Settings()
    assert settings.port == 9001
    assert settings.environment == "production"
    assert settings.version == "1.2.3"
    assert settings.service_name == "search-test"
    assert settings.host == "0.0.0.0"
    assert settings.log_level == "DEBUG"
    assert settings.shutdown_timeout_seconds == 25
    assert settings.keep_alive_timeout_seconds == 10
    assert Settings(port=9002).port == 9002


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PORT", "0"),
        ("PORT", "65536"),
        ("PORT", "not-a-number"),
        ("PORT", "8000.5"),
        ("HOST", ""),
        ("HOST", "http://localhost"),
        ("HOST", "localhost:8000"),
        ("HOST", "999.999.999.999"),
        ("HOST", "bad host"),
        ("HOST", "-localhost"),
        ("HOST", "a" * 64),
        ("SERVICE_NAME", ""),
        ("SERVICE_NAME", "search service"),
        ("SERVICE_NAME", "a" * 64),
        ("ENVIRONMENT", "unknown"),
        ("LOG_LEVEL", "verbose"),
        ("VERSION", ""),
        ("VERSION", "invalid"),
        ("SHUTDOWN_TIMEOUT_SECONDS", "0"),
        ("SHUTDOWN_TIMEOUT_SECONDS", "301"),
        ("KEEP_ALIVE_TIMEOUT_SECONDS", "-1"),
        ("KEEP_ALIVE_TIMEOUT_SECONDS", "301"),
    ],
)
def test_invalid_configuration_fails_before_startup(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(f"SEARCH_{name}", value)
    with pytest.raises(ValidationError):
        create_app()


@pytest.mark.parametrize("host", ["localhost", "search.internal", "127.0.0.1", "::1", "0.0.0.0"])
def test_valid_hosts(host: str) -> None:
    assert Settings(host=host).host == host
