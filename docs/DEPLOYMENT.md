# CodeSense — Deployment Guide

This document explains the full production deployment of CodeSense: what infrastructure we use, what changed from the original setup, and how to redeploy.

---

## Architecture Overview

```
Your Mac (deploy.sh)
  ├── Builds backend Docker image  → pushes to Artifact Registry
  └── Builds frontend Docker image → pushes to Artifact Registry
                                          ↓
                              Google Artifact Registry
                              (us-central1-docker.pkg.dev/codesense-prod/codesense)
                                          ↓
                                    GCP VM (codesense-vm)
                                    Project: codesense-prod (no org)
                                    Zone: us-central1-a
                                    Machine: e2-standard-2 (2 vCPU, 8GB RAM)
                                    Static IP: 34.70.202.35
                                          ↓
                              ┌─────────────────────────────┐
                              │  Docker Compose (prod)       │
                              │  codesense         → :8000  │  ← FastAPI backend
                              │  codesense-frontend → :8080  │  ← React + nginx
                              └─────────────────────────────┘
```

**Live URLs:**
- Backend:  http://34-70-202-35.sslip.io:8000
- Frontend: http://34-70-202-35.sslip.io:8080
- Health:   http://34-70-202-35.sslip.io:8000/health

> `sslip.io` is a free DNS service that maps `34-70-202-35.sslip.io` → `34.70.202.35` automatically. No domain setup needed.

---

## GCP Project

| Field | Value |
|---|---|
| Project Name | CodeSense-prod |
| Project ID | `codesense-prod` |
| Organization | None (personal project) |
| Region | us-central1 |

The project is intentionally **outside any organization** to avoid org-level policy restrictions.

---

## Infrastructure Components

### 1. Compute Engine VM (`codesense-vm`)
- **Machine type**: e2-standard-2 (2 vCPUs, 8 GB RAM)
- **OS**: Ubuntu 22.04 LTS
- **Disk**: 50 GB
- **Static IP**: 34.70.202.35
- **Firewall tags**: `codesense-server` (allows TCP 80, 443, 8000, 8080)
- **Service account**: default compute SA (`426890385198-compute@developer.gserviceaccount.com`)

### 2. Artifact Registry
- **Repository**: `codesense` (Docker format, us-central1)
- **Backend image**: `us-central1-docker.pkg.dev/codesense-prod/codesense/backend:latest`
- **Frontend image**: `us-central1-docker.pkg.dev/codesense-prod/codesense/frontend:latest`

> We switched from GCR (`gcr.io`) to Artifact Registry because GCR is deprecated and had persistent 403 auth issues with `docker buildx`.

### 3. Secret Manager
All secrets are stored in GCP Secret Manager and fetched at deploy time by `deploy/start.sh`. The VM's service account has `roles/secretmanager.secretAccessor` on each secret.

| Secret Name | Description |
|---|---|
| `GITHUB_TOKEN` | PAT from the CCodeSense GitHub account |
| `OPENROUTER_API_KEY` | OpenRouter API key for LLM calls |
| `MODEL_NAME` | LLM model (e.g. `openrouter/deepseek/deepseek-coder`) |
| `GITHUB_APP_ID` | GitHub App numeric ID |
| `GITHUB_APP_PRIVATE_KEY` | GitHub App RSA private key (PEM format) |

### 4. GitHub App (`ccodesense`)
- **Owner**: CCodeSense GitHub account (dedicated bot account)
- **Webhook URL**: `http://34-70-202-35.sslip.io/webhook/github`
- **Permissions**: Pull requests (R/W), Issues (R/W), Contents (R/W)
- **Events**: Issue comments
- **Visibility**: Any account (public app — anyone can install it)

---

## What Changed From the Original Setup

### GitHub App Authentication (vs PAT)
**Problem**: The original setup used a personal PAT tied to one GitHub user. Other users' repos returned 404 because the PAT had no access.

**Fix**: Implemented GitHub App authentication:
- App generates a short-lived installation token per repo that installs it
- Any user can install the app → CodeSense automatically gets access to their repo
- PAT is kept as a fallback if no installation ID is present

**Files changed**:
- `app/config.py` — added `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY` settings
- `app/integrations/github_api.py` — added `get_installation_token()` and `resolve_token()`
- `app/graph/state.py` — added `installation_id` field to `WorkflowState`
- `app/services/webhook_parser.py` — extracts `installation.id` from webhook payload
- `app/graph/workflow.py`, `app/queue.py`, `app/main.py` — pass `installation_id` through pipeline
- `app/agents/hunter.py`, `app/agents/evaluator.py`, `app/services/pr_reporter.py` — use `resolve_token()` instead of raw PAT
- `requirements.txt` — added `PyJWT==2.9.0`

### Multi-Stack Docker Sandbox
**Problem**: CodeSense only supported Python projects.

**Fix**: Added automatic stack detection and per-stack Docker sandbox execution:
- Detects Python, Node.js, Go, Java, Ruby, Rust from repo files
- Spins up the correct sandbox container for each stack
- Uses Docker socket mounting (sibling containers, no Docker-in-Docker)

**Files changed**:
- `app/services/stack_detector.py` — new file, detects tech stack
- `app/services/docker_executor.py` — rewrote to support multi-stack

### Frontend Dashboard
**Added**: React + TypeScript frontend with real-time job monitoring.
- Shows all CodeSense jobs with status
- Per-job detail view with stage timings
- SSE (Server-Sent Events) for live updates
- Built with Vite, React Router, Tailwind CSS
- Served via nginx in production (proxies `/api/` and `/events/` to backend)

### Production Deploy Pipeline
**Added**: Full deploy pipeline from Mac → GCR → VM.

**Files added/changed**:
- `deploy.sh` — builds + pushes both images, SSHes into VM to deploy
- `deploy/start.sh` — runs on VM: fetches secrets, pulls images, starts containers
- `deploy/setup.sh` — one-time VM setup: installs Docker, nginx, certbot
- `deploy/gcp_provision.sh` — one-time GCP setup: creates VM, firewall rules, secrets
- `docker-compose.prod.yml` — production compose: backend + frontend, no build context
- `Dockerfile` — backend container
- `frontend/Dockerfile` — frontend container (Node build → nginx serve)

---

## How to Deploy (from scratch)

### Prerequisites
- `gcloud` CLI installed and authenticated
- `docker` with `buildx` support
- Access to `codesense-prod` GCP project

### Step 1 — One-time GCP provisioning
```bash
export GCP_PROJECT_ID=codesense-prod
export GITHUB_TOKEN=ghp_xxxx   # CCodeSense PAT
bash deploy/gcp_provision.sh
```

This creates the VM, static IP, firewall rules, and base secrets.

### Step 2 — Add remaining secrets
```bash
echo -n "your-openrouter-key" | gcloud secrets create OPENROUTER_API_KEY --data-file=- --project=codesense-prod
echo -n "your-app-id" | gcloud secrets create GITHUB_APP_ID --data-file=- --project=codesense-prod
echo -n "$(cat private-key.pem)" | gcloud secrets create GITHUB_APP_PRIVATE_KEY --data-file=- --project=codesense-prod
```

Grant VM access:
```bash
SA="426890385198-compute@developer.gserviceaccount.com"
for SECRET in OPENROUTER_API_KEY GITHUB_APP_ID GITHUB_APP_PRIVATE_KEY; do
  gcloud secrets add-iam-policy-binding $SECRET \
    --member="serviceAccount:${SA}" \
    --role="roles/secretmanager.secretAccessor" \
    --project=codesense-prod
done
```

### Step 3 — One-time VM setup (installs Docker)
```bash
# SCP deploy scripts to VM
gcloud compute scp --recurse deploy/ codesense-vm:~/CodeSense/deploy --zone=us-central1-a --project=codesense-prod
gcloud compute scp docker-compose.prod.yml codesense-vm:~/CodeSense/docker-compose.prod.yml --zone=us-central1-a --project=codesense-prod

# Run setup
gcloud compute ssh codesense-vm --zone=us-central1-a --project=codesense-prod -- 'bash ~/CodeSense/deploy/setup.sh'
```

### Step 4 — Authenticate Docker with Artifact Registry
```bash
gcloud services enable artifactregistry.googleapis.com --project=codesense-prod
gcloud artifacts repositories create codesense --repository-format=docker --location=us-central1 --project=codesense-prod
gcloud auth configure-docker us-central1-docker.pkg.dev
```

### Step 5 — Deploy
```bash
cd /path/to/CodeSense
bash deploy.sh
```

This builds both images, pushes to Artifact Registry, and restarts containers on the VM.

---

## How to Redeploy (after code changes)

Just run from your Mac:
```bash
bash deploy.sh
```

---

## Useful Commands

```bash
# SSH into VM
gcloud compute ssh codesense-vm --zone=us-central1-a --project=codesense-prod

# View backend logs
gcloud compute ssh codesense-vm --zone=us-central1-a --project=codesense-prod -- 'docker logs -f codesense'

# Check running containers
gcloud compute ssh codesense-vm --zone=us-central1-a --project=codesense-prod -- 'docker ps'

# Health check
curl http://34-70-202-35.sslip.io:8000/health
```

---

## GitHub App — User Installation

For any user to use CodeSense on their repo:
1. Visit: `https://github.com/apps/ccodesense/installations/new`
2. Select their repo
3. Click **Install**

CodeSense will then automatically have access to their repo via installation tokens.
