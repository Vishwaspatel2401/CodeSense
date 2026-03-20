#!/bin/bash
set -e

GCP_PROJECT_ID="codesense-prod"
ZONE="us-central1-a"
VM_NAME="codesense-vm"
BACKEND_IMAGE="us-central1-docker.pkg.dev/${GCP_PROJECT_ID}/codesense/backend:latest"
FRONTEND_IMAGE="us-central1-docker.pkg.dev/${GCP_PROJECT_ID}/codesense/frontend:latest"

echo ""
echo "======================================"
echo "  CodeSense Deploy"
echo "======================================"
echo ""

echo "=== [1/3] Building & pushing backend image ==="
docker buildx build --platform linux/amd64 \
  -t "${BACKEND_IMAGE}" \
  --push .

echo ""
echo "=== [2/3] Building & pushing frontend image ==="
docker buildx build --platform linux/amd64 \
  -t "${FRONTEND_IMAGE}" \
  --push ./frontend

echo ""
echo "=== [3/3] Deploying to VM ==="
gcloud compute ssh "${VM_NAME}" --zone="${ZONE}" \
  --project="${GCP_PROJECT_ID}" -- \
  "GCP_PROJECT_ID=${GCP_PROJECT_ID} bash ~/CodeSense/deploy/start.sh"

echo ""
echo "======================================"
echo "  Done! CodeSense is live."
echo "  Backend:  http://34-70-202-35.sslip.io:8000"
echo "  Frontend: http://34-70-202-35.sslip.io:8080"
echo "======================================"
echo ""
