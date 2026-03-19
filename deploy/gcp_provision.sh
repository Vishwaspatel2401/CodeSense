#!/usr/bin/env bash
# =============================================================================
# deploy/gcp_provision.sh — Create the GCE VM + all GCP resources
#
# Run this ONCE from your Mac to provision everything:
#   bash deploy/gcp_provision.sh
#
# Prerequisites:
#   - gcloud CLI installed and authenticated (gcloud auth login)
#   - A GCP project with billing enabled
#   - Set the variables below
# =============================================================================
set -euo pipefail

# ── CONFIGURE THESE ──────────────────────────────────────────────────────────
GCP_PROJECT_ID="${GCP_PROJECT_ID:-}"          # e.g. my-project-123
GCP_ZONE="${GCP_ZONE:-us-central1-a}"
GITHUB_TOKEN="${GITHUB_TOKEN:-}"              # ghp_xxx... (classic PAT)
MODEL_NAME="${MODEL_NAME:-openrouter/deepseek/deepseek-coder}"
# ─────────────────────────────────────────────────────────────────────────────

if [[ -z "$GCP_PROJECT_ID" ]]; then
  echo "ERROR: Set GCP_PROJECT_ID before running this script."
  echo "  export GCP_PROJECT_ID=my-project-123"
  exit 1
fi

if [[ -z "$GITHUB_TOKEN" ]]; then
  echo "ERROR: Set GITHUB_TOKEN before running this script."
  echo "  export GITHUB_TOKEN=ghp_xxx"
  exit 1
fi

gcloud config set project "$GCP_PROJECT_ID"

# ── Enable required APIs ──────────────────────────────────────────────────────
echo "=== Enabling GCP APIs ==="
gcloud services enable \
  compute.googleapis.com \
  secretmanager.googleapis.com \
  containerregistry.googleapis.com \
  --project="$GCP_PROJECT_ID"

# ── Reserve a static external IP ─────────────────────────────────────────────
echo "=== Reserving static IP ==="
gcloud compute addresses create codesense-ip \
  --region=us-central1 \
  --project="$GCP_PROJECT_ID" \
  2>/dev/null || echo "(address already exists, skipping)"

STATIC_IP=$(gcloud compute addresses describe codesense-ip \
  --region=us-central1 \
  --project="$GCP_PROJECT_ID" \
  --format='get(address)')
echo "Static IP: ${STATIC_IP}"

# ── Create the VM ─────────────────────────────────────────────────────────────
echo "=== Creating Compute Engine VM (e2-standard-2) ==="
gcloud compute instances create codesense-vm \
  --project="$GCP_PROJECT_ID" \
  --zone="$GCP_ZONE" \
  --machine-type=e2-standard-2 \
  --image-family=ubuntu-2204-lts \
  --image-project=ubuntu-os-cloud \
  --boot-disk-size=50GB \
  --boot-disk-type=pd-standard \
  --tags=codesense-server \
  --address="$STATIC_IP" \
  --scopes=cloud-platform \
  2>/dev/null || echo "(VM already exists, skipping)"

# ── Firewall rules ────────────────────────────────────────────────────────────
echo "=== Creating firewall rules ==="
gcloud compute firewall-rules create allow-http-codesense \
  --allow=tcp:80 \
  --target-tags=codesense-server \
  --project="$GCP_PROJECT_ID" \
  2>/dev/null || echo "(http rule already exists)"

gcloud compute firewall-rules create allow-https-codesense \
  --allow=tcp:443 \
  --target-tags=codesense-server \
  --project="$GCP_PROJECT_ID" \
  2>/dev/null || echo "(https rule already exists)"

# ── Store secrets in Secret Manager ──────────────────────────────────────────
echo "=== Storing secrets in Secret Manager ==="

# GITHUB_TOKEN
if gcloud secrets describe GITHUB_TOKEN --project="$GCP_PROJECT_ID" &>/dev/null; then
  echo -n "$GITHUB_TOKEN" | gcloud secrets versions add GITHUB_TOKEN \
    --data-file=- --project="$GCP_PROJECT_ID"
  echo "Updated GITHUB_TOKEN secret"
else
  echo -n "$GITHUB_TOKEN" | gcloud secrets create GITHUB_TOKEN \
    --data-file=- \
    --replication-policy=automatic \
    --project="$GCP_PROJECT_ID"
  echo "Created GITHUB_TOKEN secret"
fi

# MODEL_NAME
if gcloud secrets describe MODEL_NAME --project="$GCP_PROJECT_ID" &>/dev/null; then
  echo -n "$MODEL_NAME" | gcloud secrets versions add MODEL_NAME \
    --data-file=- --project="$GCP_PROJECT_ID"
  echo "Updated MODEL_NAME secret"
else
  echo -n "$MODEL_NAME" | gcloud secrets create MODEL_NAME \
    --data-file=- \
    --replication-policy=automatic \
    --project="$GCP_PROJECT_ID"
  echo "Created MODEL_NAME secret"
fi

# ── Grant VM service account access to secrets ────────────────────────────────
echo "=== Granting secret access to VM service account ==="
SA=$(gcloud compute instances describe codesense-vm \
  --zone="$GCP_ZONE" \
  --project="$GCP_PROJECT_ID" \
  --format='get(serviceAccounts[0].email)')

for SECRET in GITHUB_TOKEN MODEL_NAME; do
  gcloud secrets add-iam-policy-binding "$SECRET" \
    --member="serviceAccount:${SA}" \
    --role="roles/secretmanager.secretAccessor" \
    --project="$GCP_PROJECT_ID" \
    2>/dev/null || true
done

echo ""
echo "======================================================"
echo " GCP resources provisioned successfully!"
echo ""
echo " VM external IP: ${STATIC_IP}"
echo ""
echo " NEXT STEPS:"
echo " 1. Point your domain's A record to: ${STATIC_IP}"
echo " 2. SSH into the VM and run setup.sh:"
echo "    gcloud compute ssh codesense-vm --zone=${GCP_ZONE} -- \\"
echo "      'DOMAIN=codesense.yourdomain.com EMAIL=you@email.com bash ~/CodeSense/deploy/setup.sh'"
echo " 3. Build and push the Docker image:"
echo "    docker build -t gcr.io/${GCP_PROJECT_ID}/codesense:latest ."
echo "    docker push gcr.io/${GCP_PROJECT_ID}/codesense:latest"
echo " 4. Deploy:"
echo "    gcloud compute ssh codesense-vm --zone=${GCP_ZONE} -- \\"
echo "      'GCP_PROJECT_ID=${GCP_PROJECT_ID} bash ~/CodeSense/deploy/start.sh'"
echo " 5. Set GitHub webhook URL to: https://codesense.yourdomain.com/webhook/github"
echo "======================================================"
