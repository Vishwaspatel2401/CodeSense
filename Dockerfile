# ── CodeSense — production image ──────────────────────────────────────────────
# Runs inside a GCE VM; the Docker *daemon* lives on the host.
# The container accesses it via the socket mount:
#   -v /var/run/docker.sock:/var/run/docker.sock
# This lets CodeSense spawn sibling containers (one per detected stack) without
# Docker-in-Docker complexity.
# ──────────────────────────────────────────────────────────────────────────────

FROM python:3.12-slim

# git  — clones target repos for patch evaluation
# curl — health-check probes
RUN apt-get update && apt-get install -y --no-install-recommends \
        git \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps first so Docker layer-caches them separately from code
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Ensure log directory exists (LOG_FILE defaults to logs/codesense.log)
RUN mkdir -p logs

EXPOSE 8000

# Single worker — required because the job queue is in-memory (process-local).
# For horizontal scaling, replace InMemoryJobQueue with Cloud Tasks first.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
