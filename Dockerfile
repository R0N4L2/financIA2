# FinancIA2 — imagen de contenedor (solo paper trading).
#
# Compatible con Kiri (github.com/libracoder/kiri), Docker Engine y Docker Desktop:
# Dockerfile clásico, sin sintaxis exclusiva de BuildKit (sin "# syntax=",
# sin --mount=type=cache, sin heredocs).
#
# Etapas:
#   builder  -> crea el entorno virtual /opt/venv con FinancIA2 y sus extras.
#   test     -> builder + extras "dev" + tests/ (CI: docker build --target test).
#   runtime  -> imagen final y por defecto, mínima y sin root.
#
# EXTRAS controla las dependencias opcionales de pyproject.toml. Es el punto de
# extensión para añadir capacidades sin tocar este archivo, por ejemplo:
#   docker build --build-arg EXTRAS=providers,research -t financia2:investigacion .
# (o FINANCIA2_EXTRAS en .env.contenedores para compose).

ARG PYTHON_IMAGE=python:3.11-slim-bookworm

# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS builder

ARG EXTRAS=providers
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --upgrade pip setuptools wheel \
 && pip install --no-cache-dir ".[${EXTRAS}]"

# ---------------------------------------------------------------------------
FROM builder AS test

ARG EXTRAS=providers
RUN pip install --no-cache-dir ".[${EXTRAS},dev]"
COPY config ./config
COPY tests ./tests
ENV FINANCIA2_HOME=/build \
    PYTHONUNBUFFERED=1 \
    TZ=UTC
# The Claude Code harness test measures CLAUDE.md/.claude/scripts, which never enter the image
# (.dockerignore); it runs in the normal CI jobs instead.
CMD ["python", "-m", "pytest", "-q", "--ignore=tests/test_harness_budget.py"]

# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

ARG EXTRAS=providers
LABEL org.opencontainers.image.title="FinancIA2" \
      org.opencontainers.image.description="Plataforma cuantitativa local (Polars, Parquet, DuckDB) con paper trading" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.licenses="Proprietary" \
      io.financia2.extras="${EXTRAS}" \
      io.financia2.trading-mode="paper"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    FINANCIA2_HOME=/app \
    TZ=UTC \
    POLARS_MAX_THREADS=4 \
    XDG_CACHE_HOME=/tmp/cache

RUN groupadd --system --gid 10001 financia \
 && useradd --system --uid 10001 --gid 10001 --home-dir /app --no-create-home \
      --shell /usr/sbin/nologin financia

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY config ./config
RUN mkdir -p data/lake data/runtime data/web logs models/artifacts \
 && chown -R financia:financia data logs models

USER financia
ENTRYPOINT ["financia2"]
CMD ["doctor"]
