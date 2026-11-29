# Multi-stage single-container build for ReliaForge Console + Backend + Official Plugins.
# Expects build context containing reliaforge-backend/, reliaforge-frontend/, and reliaforge-plugins/.
# Example:
#   docker build -f reliaforge-plugins/deploy/Dockerfile -t reliaforge-suite:latest .

FROM node:22-slim AS frontend-builder
WORKDIR /build
COPY reliaforge-frontend/ /build/reliaforge-frontend/
WORKDIR /build/reliaforge-frontend
RUN npm ci && npm run build

FROM node:22-slim AS plugins-ui-builder
WORKDIR /build
COPY reliaforge-frontend/packages/plugin-sdk/ /build/reliaforge-frontend/packages/plugin-sdk/
COPY reliaforge-plugins/ /build/reliaforge-plugins/
WORKDIR /build/reliaforge-plugins
RUN node -e "const fs=require('fs');const p=JSON.parse(fs.readFileSync('package.json','utf8'));p.devDependencies['@reliaforge/plugin-sdk']='file:../reliaforge-frontend/packages/plugin-sdk';fs.writeFileSync('package.json',JSON.stringify(p,null,2)+'\n');" \
 && npm install --no-audit --no-fund \
 && npm run build

FROM python:3.12-slim AS runtime
LABEL org.opencontainers.image.source="https://github.com/ReliaForge/reliaforge-plugins" \
      org.opencontainers.image.url="https://reliaforge.dev/" \
      org.opencontainers.image.documentation="https://docs.reliaforge.dev/" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.title="ReliaForge" \
      org.opencontainers.image.description="Self-hosted console, FastAPI plugin runtime, and official infrastructure plugins."

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RELIAFORGE_HOST=0.0.0.0 \
    RELIAFORGE_PORT=8000 \
    RELIAFORGE_CONSOLE_DIR=/app/console \
    RELIAFORGE_DISABLED_PLUGINS='["demo","runbook"]'

WORKDIR /app
RUN addgroup --system reliaforge && adduser --system --ingroup reliaforge reliaforge

COPY reliaforge-backend/ /tmp/src/reliaforge-backend/
COPY reliaforge-plugins/ /tmp/src/reliaforge-plugins/
COPY --from=plugins-ui-builder /build/reliaforge-plugins/src/reliaforge_plugins/plugins/ /tmp/src/reliaforge-plugins/src/reliaforge_plugins/plugins/
COPY --from=frontend-builder /build/reliaforge-frontend/dist/ /app/console/

RUN pip install --no-cache-dir /tmp/src/reliaforge-backend "/tmp/src/reliaforge-plugins[all]" \
 && mkdir -p /app/examples /var/lib/reliaforge \
 && cp -r /tmp/src/reliaforge-plugins/examples/runbooks /app/examples/runbooks \
 && find /app/examples/runbooks -type d -name __pycache__ -prune -exec rm -rf {} + \
 && rm -rf /tmp/src \
 && chown -R reliaforge:reliaforge /app /var/lib/reliaforge

USER reliaforge
EXPOSE 8000
CMD ["reliaforge"]
