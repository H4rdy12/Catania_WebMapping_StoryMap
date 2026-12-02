# Dev environment: Python + Node + tippecanoe, so `make build` works anywhere
# (GitHub Codespaces, or VS Code "Reopen in Container" with Docker).
FROM mcr.microsoft.com/devcontainers/python:3.12

ARG TIPPECANOE_VERSION=2.79.0

RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential libsqlite3-dev zlib1g-dev \
 && git clone --depth 1 --branch ${TIPPECANOE_VERSION} https://github.com/felt/tippecanoe.git /tmp/tippecanoe \
 && make -C /tmp/tippecanoe -j"$(nproc)" \
 && make -C /tmp/tippecanoe install \
 && rm -rf /tmp/tippecanoe /var/lib/apt/lists/*
