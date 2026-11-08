# The CLI can also be overridden with an immutable docker@sha256 reference.
ARG DOCKER_CLI_IMAGE=docker:29-cli@sha256:5e6baf67325a79f64ed3bed6863954d5e05d0f3d4e57cbdb14809346814bbfdb
FROM ${DOCKER_CLI_IMAGE} AS docker-cli

# Use the same native toolchain as the integration runtime. The s6 entrypoint
# must not run in a CI job; Python packages are still resolved by uv --frozen.
FROM ghcr.io/paperless-ngx/paperless-ngx:3.3.1@sha256:cb91bfb468e63025a9d10c01b54c33665113668eee61b490db96de19b860b9c4
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       bash git coreutils ca-certificates tesseract-ocr-por \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m pip install --no-cache-dir uv==0.11.11
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker-cli /usr/local/libexec/docker/cli-plugins/ /usr/local/libexec/docker/cli-plugins/
RUN python3 -c "import platform; assert platform.python_version() == '3.14.8', platform.python_version()" \
    && bash --version >/dev/null \
    && git --version \
    && uv --version \
    && docker --version \
    && docker compose version \
    && docker buildx version \
    && tesseract --list-langs
WORKDIR /workspace
ENTRYPOINT []
CMD ["bash"]
