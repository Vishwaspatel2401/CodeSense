#!/usr/bin/env bash
# =============================================================================
# deploy/start.sh — Run on every deploy to update CodeSense
#
# Usage (from your Mac):
#   gcloud compute ssh codesense-vm --zone=us-central1-a -- \
#     'GCP_PROJECT_ID=my-project bash ~/CodeSense/deploy/start.sh'
#
# Or set GCP_PROJECT_ID in the environment beforehand.
#
# What it does:
#   1. Reads GITHUB_TOKEN and MODEL_NAME from GCP Secret Manager
#   2. Authenticates Docker with Google Container Registry (GCR)
#   3. Pulls the latest CodeSense image
#   4. Restarts the container with the new image
# =============================================================================
set -euo pipefail

# ── Resolve GCP project ───────────────────────────────────────────────────────
GCP_PROJECT_ID="${GCP_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"

if [[ -z "$GCP_PROJECT_ID" ]]; then
  echo "ERROR: GCP_PROJECT_ID is not set and could not be auto-detected."
  echo "  Set it explicitly:  GCP_PROJECT_ID=my-project bash deploy/start.sh"
  exit 1
fi

echo "=== Project: ${GCP_PROJECT_ID} ==="

# ── Pull secrets from Secret Manager ─────────────────────────────────────────
echo "=== Fetching secrets from Secret Manager ==="
export GITHUB_TOKEN
GITHUB_TOKEN=$(gcloud secrets versions access latest \
  --secret="GITHUB_TOKEN" \
  --project="${GCP_PROJECT_ID}")

export MODEL_NAME
MODEL_NAME=$(gcloud secrets versions access latest \
  --secret="MODEL_NAME" \
  --project="${GCP_PROJECT_ID}" 2>/dev/null \
  || echo "openrouter/deepseek/deepseek-coder")   # fall back to default

export GITHUB_APP_ID
GITHUB_APP_ID=$(gcloud secrets versions access latest \
  --secret="GITHUB_APP_ID" \
  --project="${GCP_PROJECT_ID}" 2>/dev/null \
  || echo "")   # optional — fall back to empty (PAT mode)

export GITHUB_APP_PRIVATE_KEY
GITHUB_APP_PRIVATE_KEY=$(gcloud secrets versions access latest \
  --secret="GITHUB_APP_PRIVATE_KEY" \
  --project="${GCP_PROJECT_ID}" 2>/dev/null \
  || echo "")   # optional — fall back to empty (PAT mode)

export GCP_PROJECT_ID

# ── Authenticate Docker with GCR ──────────────────────────────────────────────
echo "=== Authenticating Docker with GCR ==="
gcloud auth configure-docker --quiet

# ── Pull latest image ─────────────────────────────────────────────────────────
IMAGE="gcr.io/${GCP_PROJECT_ID}/codesense:latest"
echo "=== Pulling ${IMAGE} ==="
docker pull "${IMAGE}"

# ── (Re)start container ───────────────────────────────────────────────────────
COMPOSE_FILE="$(dirname "$0")/../docker-compose.prod.yml"
echo "=== Starting CodeSense ==="
docker-compose -f "${COMPOSE_FILE}" up -d --force-recreate

# ── Health check ──────────────────────────────────────────────────────────────
echo "=== Waiting for health check ==="
sleep 5
if curl -sf http://localhost:8000/health > /dev/null; then
  echo ""
  echo "======================================================"
  echo " CodeSense is running!"
  echo " Health: http://localhost:8000/health"
  echo " Logs:   docker logs -f codesense"
  echo "======================================================"
else
  echo "WARNING: Health check failed — check logs:"
  docker logs --tail=50 codesense
  exit 1
fi
