# Imagem da API e dos workers. Contexto: raiz do repositório.
#   docker build -f infrastructure/docker/python.Dockerfile \
#     --build-arg PACKAGE=soren-api --build-arg APP=soren_api.main:app .
#   Worker: --build-arg SYSTEM_PACKAGES="libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0
#     fonts-dejavu-core" (o PDF do Relatório técnico).
FROM python:3.12-slim AS build
ARG PACKAGE
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
RUN pip install --no-cache-dir uv==0.9.5
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY apps/api apps/api
COPY packages/alerts packages/alerts
COPY packages/connectors packages/connectors
COPY packages/contracts packages/contracts
COPY packages/correlation packages/correlation
COPY packages/db packages/db
COPY packages/diagnosis-engine packages/diagnosis-engine
COPY packages/knowledge packages/knowledge
COPY packages/observability packages/observability
COPY packages/security packages/security
COPY workers/connectors workers/connectors
COPY workers/correlation workers/correlation
COPY workers/diagnosis workers/diagnosis
COPY workers/ingestion workers/ingestion
COPY workers/notifier workers/notifier
COPY workers/relay workers/relay
COPY workers/runtime workers/runtime
RUN uv sync --frozen --no-dev --no-editable --package "$PACKAGE"

FROM python:3.12-slim
ARG APP
# Bibliotecas do sistema de quem precisa: o worker gera o PDF do Relatório técnico (#32) com o
# WeasyPrint (Pango, HarfBuzz) e a fonte DejaVu, que cobre o português.
ARG SYSTEM_PACKAGES=""
RUN if [ -n "$SYSTEM_PACKAGES" ]; then \
      apt-get update && apt-get install -y --no-install-recommends $SYSTEM_PACKAGES \
      && rm -rf /var/lib/apt/lists/*; \
    fi
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 APP=$APP XDG_CACHE_HOME=/tmp/cache
RUN useradd --system --uid 10001 soren
WORKDIR /app
COPY --from=build /app/.venv .venv
USER 10001
# O Railway informa a porta em $PORT. HOST=:: escutaria só em IPv6 (o asyncio
# liga o socket com IPV6_V6ONLY); o padrão 0.0.0.0 atende o healthcheck do Railway.
CMD ["sh", "-c", "exec uvicorn \"$APP\" --host \"${HOST:-0.0.0.0}\" --port \"${PORT:-8080}\""]
