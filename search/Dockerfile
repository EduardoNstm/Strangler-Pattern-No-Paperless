FROM python:3.14.5-slim-bookworm AS builder

COPY --from=ghcr.io/astral-sh/uv:0.11.11 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --all-extras --no-dev --group build --no-install-project
COPY src ./src
RUN uv sync --locked --all-extras --no-dev --group build --no-editable --no-build-isolation \
    && uv sync --locked --all-extras --no-dev --no-editable --no-build-isolation

FROM python:3.14.5-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SEARCH_HOST=0.0.0.0 \
    SEARCH_PORT=8000 \
    SEARCH_ENVIRONMENT=production \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 10001 search && useradd --uid 10001 --gid search --no-create-home search
COPY --from=builder /app/.venv /app/.venv
USER 10001:10001
EXPOSE 8000
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('SEARCH_PORT', '8000') + '/health/live', timeout=2).close()"]
CMD ["search-service"]

