# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:latest AS uv

FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=uv /uv /uvx /usr/local/bin/

RUN groupadd --gid 1000 ibk \
    && useradd --uid 1000 --gid 1000 --no-create-home --home-dir /data --shell /usr/sbin/nologin ibk \
    && mkdir -p /data \
    && chown ibk:ibk /data

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY QuickBooks-Prep.IIF ./
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH"

USER ibk
EXPOSE 8888

ENTRYPOINT ["ibk"]
CMD ["--config", "/config/config.toml"]
