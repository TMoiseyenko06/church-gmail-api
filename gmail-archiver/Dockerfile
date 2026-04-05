# ── Build stage ───────────────────────────────────────────────────────────────
FROM python:3.11-slim AS builder

WORKDIR /build

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc \
        libffi-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt


# ── Runtime stage ─────────────────────────────────────────────────────────────
FROM python:3.11-slim

# Create a non-root user (uid 1000) so the container doesn't run as root
RUN groupadd -g 1000 appuser && \
    useradd  -u 1000 -g appuser -m -s /bin/bash appuser

# Copy installed packages from builder
COPY --from=builder /install /usr/local

WORKDIR /app

# Copy application source
COPY app/ /app/

# Create the directories the app will write to (they will be bind-mounted at
# runtime, but having them in the image avoids permission errors if the user
# forgets to create the host directories first).
RUN mkdir -p /config /archive /logs && \
    chown -R appuser:appuser /app /config /archive /logs

USER appuser

EXPOSE 8080

# Health check — polls the /health endpoint every 30 seconds
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health')"

ENTRYPOINT ["python", "main.py"]
CMD ["--daemon"]
