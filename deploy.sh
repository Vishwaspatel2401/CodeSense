#!/bin/bash
set -e

GCP_PROJECT_ID="project-9483dfc8-280f-4672-92d"
ZONE="us-central1-a"
VM_NAME="codesense-vm"
IMAGE="gcr.io/${GCP_PROJECT_ID}/codesense:latest"

echo ""
echo "======================================"
echo "  CodeSense Deploy"
echo "======================================"
echo ""

echo "=== [1/2] Building & pushing image ==="
docker buildx build --platform linux/amd64 \
  -t "${IMAGE}" \
  --push .

echo ""
echo "=== [2/2] Deploying to VM ==="
gcloud compute ssh "${VM_NAME}" --zone="${ZONE}" \
  --project="${GCP_PROJECT_ID}" -- \
  "GCP_PROJECT_ID=${GCP_PROJECT_ID} bash ~/CodeSense/deploy/deploy/start.sh"

echo ""
echo "======================================"
echo "  Done! CodeSense is live at:"
echo "  https://34-122-34-44.sslip.io"
echo "======================================"
echo ""
