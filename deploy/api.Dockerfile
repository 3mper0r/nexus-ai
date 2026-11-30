# NEXUS AI API (M6, ADR 0037). Build from the repository root:
#   docker build -f deploy/api.Dockerfile -t nexus-api .
# Base images are pinned by digest; dependencies by uv.lock; the embedding model by
# revision and by the SHA-256 manifest deploy/model.sha256 (checked at build time).

# Images are named literally (not through ARG) so Dependabot can propose updates (M6 audit F12).

FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /app
# Dependencies first (cached layer): locked, no dev or eval groups.
COPY apps/api/pyproject.toml apps/api/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY apps/api/src ./src
COPY apps/api/migrations ./migrations
COPY apps/api/alembic.ini ./
RUN uv sync --locked --no-dev --no-editable
# The pinned embedding model, verified file by file against the committed manifest.
COPY deploy/model.sha256 /tmp/model.sha256
ENV EMBEDDING_CACHE_DIR=/opt/models
RUN POSTGRES_PASSWORD=build-time-only /opt/venv/bin/python -m nexus_api.embeddings.download \
 && cd /opt/models/models--intfloat--multilingual-e5-small/snapshots/614241f622f53c4eeff9890bdc4f31cfecc418b3 \
 && sha256sum -c /tmp/model.sha256 \
 && find /opt/models -name "*.lock" -delete \
 && chmod -R a-w /opt/models

FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="nexus-api" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.source="https://github.com/3mper0r/nexus-ai"
# Debian security updates on top of the pinned base (M6, A.5: fixable HIGH findings in
# PAM, zlib, zstd). The base stays pinned by digest; a release records its image digest.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
# No privilege escalation inside the container (M6 audit F8): no setuid/setgid programs,
# and pip, which never runs in production, is gone (F10).
RUN find / -xdev -perm /6000 -type f -exec chmod a-s {} + \
 && rm -rf /usr/local/lib/python3.12/site-packages/pip /usr/local/lib/python3.12/site-packages/pip-* \
      /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12
RUN groupadd --gid 10001 nexus && useradd --uid 10001 --gid nexus --no-create-home --shell /usr/sbin/nologin nexus
COPY --from=build --chown=root:root /opt/venv /opt/venv
COPY --from=build --chown=root:root /app /app
COPY --from=build --chown=root:root /opt/models /opt/models
WORKDIR /app
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    LOG_FORMAT=json \
    EMBEDDING_CACHE_DIR=/opt/models \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_HOME=/tmp/hf
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=2).status == 200 else 1)"]
# Exactly one process (ADR 0037): per-process limits, throttling and the ingestion queue
# assume it; a second process refuses to start (single-process lock).
# --no-proxy-headers: uvicorn never rewrites the client address from X-Forwarded-For;
# only the API's own trusted-proxy check accepts a stated client IP (amendment A.2).
CMD ["uvicorn", "nexus_api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--timeout-graceful-shutdown", "25", "--no-access-log", \
     "--no-server-header", "--no-proxy-headers"]
