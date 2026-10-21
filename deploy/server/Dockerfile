# syntax=docker/dockerfile:1
# Build from THIS checkout, never from the upstream SQLBot application image.
ARG BUILD_BASE=registry.cn-qingdao.aliyuncs.com/dataease/sqlbot-base:latest
ARG RUNTIME_BASE=registry.cn-qingdao.aliyuncs.com/dataease/sqlbot-python-pg:latest
ARG VECTOR_IMAGE=ghcr.io/1panel-dev/maxkb-vector-model:v1.0.1
FROM ${VECTOR_IMAGE} AS models
FROM node:20-bookworm-slim AS ui
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
ARG SQLBOT_MODERN_BUILD=1
RUN SQLBOT_MODERN_BUILD=${SQLBOT_MODERN_BUILD} npm run build

FROM ${BUILD_BASE} AS backend
WORKDIR /opt/sqlbot/app
# Copy across the cache mount boundary instead of linking cached packages.
ENV UV_CACHE_DIR=/root/.cache/uv UV_LINK_MODE=copy
# Keep dependency resolution and installation independent of application code.
# No uv.lock is committed yet; this layer generates and retains one alongside
# the installed dependencies. Preserve the tested image/lock before release.
COPY backend/pyproject.toml ./
RUN --mount=type=cache,id=sqlbot-uv,target=/root/.cache/uv,sharing=locked \
    uv sync --extra cpu --no-dev --no-install-project
COPY backend/ ./
# Reuse the generated lock and environment; only the local project changes.
RUN --mount=type=cache,id=sqlbot-uv,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --extra cpu --no-dev

FROM ${BUILD_BASE} AS charts
WORKDIR /opt/sqlbot/g2-ssr
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential python3 pkg-config libcairo2-dev libpango1.0-dev libjpeg-dev \
    libgif-dev librsvg2-dev libpixman-1-dev libfreetype6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY g2-ssr/package*.json ./
RUN npm ci --omit=dev
COPY g2-ssr/ ./

FROM ${RUNTIME_BASE}
ARG SOURCE_REVISION=working-tree
LABEL org.opencontainers.image.revision=${SOURCE_REVISION}
ENV PATH="/opt/sqlbot/app/.venv/bin:$PATH" PYTHONPATH=/opt/sqlbot/app PYTHONUNBUFFERED=1 TZ=Asia/Shanghai
WORKDIR /opt/sqlbot/app
COPY --from=backend /opt/sqlbot/app /opt/sqlbot/app
COPY --from=ui /build/dist /opt/sqlbot/frontend/dist
COPY --from=charts /opt/sqlbot/g2-ssr /opt/sqlbot/g2-ssr
COPY --from=models /opt/maxkb/app/model /opt/sqlbot/models
COPY g2-ssr/*.ttf /usr/share/fonts/truetype/liberation/
COPY deploy/server/supervisord.conf /opt/sqlbot/deploy/supervisord.conf
COPY deploy/server/healthcheck.py /opt/sqlbot/deploy/healthcheck.py
RUN mkdir -p /opt/sqlbot/images /opt/sqlbot/data/wecom /opt/sqlbot/data/file /opt/sqlbot/data/excel /opt/sqlbot/app/logs \
    && python -c "import pymssql, dmPython, importlib.util; assert importlib.util.find_spec('sqlbot_xpack')" \
    && node -e "require('/opt/sqlbot/g2-ssr/node_modules/@antv/g2-ssr')"
EXPOSE 8000
# Do not use the upstream entrypoint, which starts an embedded PostgreSQL.
ENTRYPOINT ["/usr/bin/supervisord", "-n", "-c", "/opt/sqlbot/deploy/supervisord.conf"]
