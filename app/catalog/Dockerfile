# syntax=docker/dockerfile:1.7
# Build context is ./app so the shared `common` package can be copied in:
#   docker build -f app/catalog/Dockerfile -t bookshelf/catalog:dev app
ARG PYTHON_IMAGE=python:3.13-slim-bookworm

# ---- builder: resolve dependencies into an isolated virtualenv ----
FROM ${PYTHON_IMAGE} AS builder
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt

# ---- runtime: only the venv and the source, running as a non-root user ----
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="bookshelf-catalog" \
      org.opencontainers.image.source="https://github.com/puppalasatish/Cloud_Foundations" \
      org.opencontainers.image.licenses="MIT"
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SERVICE_NAME=catalog
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
WORKDIR /srv
COPY --from=builder /opt/venv /opt/venv
# Source stays owned by root, so the app user can read but not modify its own code.
COPY common ./common
COPY catalog ./catalog
USER 10001:10001
EXPOSE 8001
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/healthz', timeout=2)"]
# Exec form: uvicorn is PID 1 and receives SIGTERM directly for a graceful shutdown.
CMD ["uvicorn", "catalog.main:app", "--host", "0.0.0.0", "--port", "8001", "--no-access-log", "--timeout-graceful-shutdown", "20"]