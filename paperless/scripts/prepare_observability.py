"""Generate private monitoring credentials; never print their values."""

# ruff: noqa: INP001, T201
import argparse
import json
import secrets
from pathlib import Path

from dotenv import dotenv_values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--search-env-file", type=Path, required=True)
    parser.add_argument(
        "--output", type=Path, default=Path("tmp/observability-private"),
    )
    args = parser.parse_args()
    values = dict(dotenv_values(args.search_env_file))
    registry = json.loads(values.get("SEARCH_SERVICE_CREDENTIALS") or "{}")
    if not registry:
        parser.error("The private SEARCH environment must contain its M2M registry.")
    args.output.mkdir(parents=True, exist_ok=True)
    args.output.chmod(0o700)
    tokens = {}
    for service in ("paperless", "ocr", "search"):
        token = secrets.token_hex(32)
        path = args.output.resolve() / (service + "-metrics.token")
        with path.open("x", encoding="utf-8") as output:
            output.write(token)
        path.chmod(0o644)  # Prometheus uid 65534; private parent protects host access.
        tokens[service] = token
        values[service.upper() + "_METRICS_TOKEN_FILE"] = path.as_posix()
    values["PAPERLESS_METRICS_TOKEN"] = tokens["paperless"]
    values["OCR_MONITORING_TOKEN"] = tokens["ocr"]
    values["GRAFANA_ADMIN_PASSWORD"] = secrets.token_urlsafe(32)
    registry["monitoring"] = {"token": tokens["search"], "permissions": []}
    values["SEARCH_SERVICE_CREDENTIALS"] = json.dumps(registry, separators=(",", ":"))
    env = args.output.resolve() / "observability.env"
    with env.open("x", encoding="utf-8", newline="\n") as output:
        for key, value in values.items():
            if value is not None:
                output.write(key + "='" + str(value).replace("'", "\\'") + "'\n")
    env.chmod(0o600)
    print("Private environment created: " + str(env))


if __name__ == "__main__":
    main()
