# Build from the repository root:
#   docker build -f gateway/Dockerfile -t camp-tender:local .
# Base images are pinned by tag and multi-arch index digest: change both together.

FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

FROM python:3.13-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
WORKDIR /app
# Dependencies first, so a source change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md LICENSE ./
COPY gateway/src gateway/src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534
# Fixed IDs, because host/camp-tender.tmpfiles.conf and the secret files refer to them.
RUN groupadd --gid 10001 camp-tender \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin camp-tender
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
USER 10001:10001
# The slim image has no curl. A wildcard bind address is not one to connect to.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request as u; h = os.environ.get('CAMP_TENDER_API_HOST') or '127.0.0.1'; h = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(h, h); h = f'[{h}]' if ':' in h else h; p = os.environ.get('CAMP_TENDER_API_PORT') or '8099'; u.urlopen(f'http://{h}:{p}/healthz', timeout=4)"]
ENTRYPOINT ["camp-tender"]
