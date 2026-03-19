# CodeSense — Implementation Status & Architecture

> **Last updated:** March 2026
> **Branch:** `feat/multi-stack-support`
> **Deployed at:** `https://34-122-34-44.sslip.io`
> **GCP Project:** `project-9483dfc8-280f-4672-92d`

---

## Table of Contents

1. [Project Overview](#1-project-overview)
2. [System Architecture](#2-system-architecture)
3. [Component Breakdown](#3-component-breakdown)
4. [What Has Been Implemented](#4-what-has-been-implemented)
5. [Infrastructure & Deployment](#5-infrastructure--deployment)
6. [Configuration](#6-configuration)
7. [Test Suite](#7-test-suite)
8. [What Is NOT Yet Implemented](#8-what-is-not-yet-implemented)
9. [Current Project Stage](#9-current-project-stage)
10. [Known Issues & Limitations](#10-known-issues--limitations)

---

## 1. Project Overview

**CodeSense** is an autonomous code review and fix pipeline triggered by GitHub PR comments. When a developer comments `@codesense review this` on a Pull Request, CodeSense:

1. Detects which files changed in the PR
2. Auto-detects the tech stack(s) of the repository
3. Spins up isolated Docker sandbox containers (one per stack, in parallel)
4. Runs the test suite inside each sandbox
5. Posts a detailed review report back to the PR as a comment
6. Creates a draft fix PR on GitHub

The system is fully deployed on **GCP Compute Engine** and responds to live GitHub webhooks over HTTPS.

---

## 2. System Architecture

```
GitHub PR Comment
       │
       ▼
┌──────────────────────────────┐
│   FastAPI Webhook Server     │  ← /webhook/github
│   (Nginx + SSL via sslip.io) │
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────┐
│   InMemoryJobQueue           │  ← async worker, 1 job at a time
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────────────────────────────┐
│              LangGraph Workflow                       │
│                                                      │
│  ┌─────────┐    ┌─────────┐    ┌──────────────────┐  │
│  │ Hunter  │───▶│  Coder  │───▶│    Evaluator     │  │
│  └─────────┘    └─────────┘    └────────┬─────────┘  │
│                      ▲              FAIL │  PASS │    │
│                      └──────────────────┘       │    │
└─────────────────────────────────────────────────┼────┘
                                                  │
                                    ┌─────────────▼──────────────┐
                                    │   Docker Executor           │
                                    │   (parallel sandboxes)      │
                                    │                             │
                                    │  ┌──────────────────────┐  │
                                    │  │ python:3.12-slim      │  │
                                    │  │ node:20-slim          │  │ ← sibling containers
                                    │  │ golang:1.22-alpine    │  │   on host Docker daemon
                                    │  │ maven:3.9-...         │  │
                                    │  │ gradle:8-jdk21-alpine │  │
                                    │  └──────────────────────┘  │
                                    └─────────────────────────────┘
                                                  │
                                    ┌─────────────▼──────────────┐
                                    │   PR Reporter               │
                                    │   - Post comment to PR      │
                                    │   - Create draft fix PR     │
                                    └─────────────────────────────┘
```

---

## 3. Component Breakdown

### 3.1 FastAPI Server (`app/main.py`)
- **`GET /health`** — health check endpoint (used by Nginx and GCP monitoring)
- **`POST /webhook/github`** — receives GitHub webhook events, validates them, and enqueues jobs
- Uses `lifespan` context manager to start/stop the background worker

### 3.2 Webhook Parser (`app/services/webhook_parser.py`)
- Filters incoming GitHub events — only accepts `issue_comment` events that contain `@codesense`
- Returns a structured parse result (accepted/rejected + reason)

### 3.3 In-Memory Job Queue (`app/queue.py`)
- Async FIFO queue with a single background worker
- Processes one job at a time (required because of in-process state)
- Jobs are `WebhookJob` dataclass instances with request_id, event, payload, timestamp

### 3.4 LangGraph Workflow (`app/graph/workflow.py`)
The core orchestration loop. Runs three agents sequentially with retry logic:

```
Hunter → Coder → Evaluator
                    │
              FAIL (retry) → Coder → Evaluator
                    │
              PASS → PR Reporter
```

- Max 2 attempts by default
- Stage timings are recorded for every node

### 3.5 Agent — Hunter (`app/agents/hunter.py`)
- Calls GitHub API to get the list of changed files in the PR
- Identifies the **primary file** (first changed file) and **context files** (remaining changed files)
- Builds a `TargetDossier` — the structured input for the Coder agent
- Assigns a risk level (currently hardcoded to 4)

### 3.6 Agent — Coder (`app/agents/coder.py`)
- Receives the `TargetDossier`
- **Current POC behaviour:** Generates a deterministic marker patch (`codesense_poc_marker.txt`) — a placeholder for the real LLM-powered fix generation
- Sets `test_command_to_run = "auto"` — stack detection at runtime resolves the actual command
- Produces a `GitPatch` with a target branch name and unified diff content

### 3.7 Agent — Evaluator (`app/agents/evaluator.py`)
- Validates the `GitPatch` format (must start with `diff --git`)
- Calls `execute_patch_in_sandbox()` — the core Docker execution engine
- On PASS → marks `final_status = "PASS"` and exits the loop
- On FAIL → populates `EvaluatorLogs` with exit code, stack trace, and feedback for the Coder retry

### 3.8 Stack Detector (`app/services/stack_detector.py`)
Auto-detects tech stacks from repository file structure.

**Supported stacks:**

| Stack | Detection File | Docker Image | Test Command |
|---|---|---|---|
| Python | `requirements.txt`, `setup.py`, `pyproject.toml` | `python:3.12-slim` | `pytest -q` |
| Node.js | `package.json` | `node:20-slim` | `npm test` |
| Java (Maven) | `pom.xml` | `maven:3.9-eclipse-temurin-21` | `mvn test -q` |
| Java (Gradle) | `build.gradle`, `build.gradle.kts` | `gradle:8-jdk21-alpine` | `gradle test` |
| Go | `go.mod` | `golang:1.22-alpine` | `go test ./...` |

**Key functions:**
- `_detect_at(path)` — detects stack at a single directory level
- `detect_stack(workdir)` — detects single stack (root first, then subdirs)
- `detect_all_stacks(workdir)` — detects ALL stacks for monorepo support:
  - Always checks root first
  - Always scans known subdirs (`backend/`, `api/`, `frontend/`, etc.)
  - Skips subdirs with the same language as root (no duplicates)
  - Returns a list of `StackConfig` objects

### 3.9 Docker Executor (`app/services/docker_executor.py`)
The sandbox execution engine. This is the most complex component.

**Flow:**
1. Clones the PR's head commit into a temp directory
2. Applies the git patch
3. Calls `detect_all_stacks()` — gets all stacks
4. Spins up **one container per stack in parallel** via `ThreadPoolExecutor`
5. Each container:
   - Mounts the cloned repo at `/workspace`
   - Runs `setup_command && test_command` inside the container
   - Has memory/CPU limits and optional network isolation
   - Is automatically cleaned up after execution
6. Aggregates results — PASS only if **all** stacks pass
7. Returns a combined `SandboxExecutionResult` with per-stack stdout sections

**`_run_container_for_stack()`** — Thread-safe helper:
- Creates its own Docker client (thread-safe)
- Pulls image if not cached locally
- Runs container with resource limits
- Cleans up container and closes Docker client in `finally` block

### 3.10 GitHub API Integration (`app/integrations/github_api.py`)
Wrapper around GitHub REST API v3:
- `fetch_pr_changed_files()` — gets list of changed files in a PR
- `fetch_pr_checkout()` — gets head SHA, branch refs for cloning
- `fetch_pr_head()` — gets head SHA and branch name for draft PR creation
- `create_branch()` — creates the `codesense/pr-{N}/...` branch
- `create_draft_pr()` — opens a draft PR with CodeSense's report as description
- `post_pr_comment()` — posts the run summary as a comment on the original PR

### 3.11 PR Reporter (`app/services/pr_reporter.py`)
Formats and posts the final report after workflow completion:
- Builds a structured Markdown comment with:
  - Run summary (status, attempts, request ID)
  - Hunter results (primary file, context files)
  - Coder results (branches, test command)
  - Stage timings (ms per agent)
  - Evaluator failure details (if failed)
  - Draft PR link (if created)
- Creates a `codesense/pr-{N}/{source-branch}` branch from the PR head
- Opens a draft PR on GitHub pointing to that branch
- Posts the comment to the original PR

---

## 4. What Has Been Implemented

### Core Pipeline ✅
- [x] FastAPI server with `/health` and `/webhook/github` endpoints
- [x] GitHub webhook parsing and `@codesense` trigger detection
- [x] Async in-memory job queue with background worker
- [x] LangGraph 3-agent workflow (Hunter → Coder → Evaluator) with retry loop
- [x] Hunter agent — fetches PR changed files from GitHub API
- [x] Coder agent — generates deterministic POC patch (placeholder for LLM)
- [x] Evaluator agent — runs sandbox and validates results
- [x] PR Reporter — posts comment + creates draft PR on GitHub

### Multi-Stack Monorepo Support ✅
- [x] `detect_all_stacks()` — detects all stacks in a repo (root + subdirectory)
- [x] Parallel container execution via `ThreadPoolExecutor`
- [x] One Docker container per detected stack
- [x] Aggregated results (PASS only if all stacks pass)
- [x] Per-stack stdout sections in the combined output
- [x] Subdir-aware container working directory (`/workspace/{subdir}`)

### Infrastructure ✅
- [x] `Dockerfile` — builds CodeSense as a production Docker image
- [x] `.dockerignore` — excludes dev files from image
- [x] `docker-compose.prod.yml` — production container config with Docker socket mount
- [x] `deploy/setup.sh` — one-time VM bootstrap (Docker, Nginx, Certbot, SSL)
- [x] `deploy/start.sh` — pulls latest image from GCR and restarts container
- [x] `deploy/gcp_provision.sh` — provisions GCP VM, firewall, static IP, Secret Manager
- [x] `deploy.sh` — single-command local deploy script (build + push + restart VM)
- [x] GCP Compute Engine VM (`e2-standard-2`, us-central1-a)
- [x] Google Container Registry (GCR) — stores `codesense:latest` image
- [x] GCP Secret Manager — stores `GITHUB_TOKEN` and `MODEL_NAME`
- [x] Nginx reverse proxy with HTTPS (Let's Encrypt cert via sslip.io)
- [x] All 5 sandbox images pre-pulled and cached on VM

### Configuration ✅
- [x] `codesense.yaml` — per-repo config (test command, sandbox settings)
- [x] `.env` / `pydantic-settings` — environment config (tokens, model name, log level)
- [x] Structured JSON logging throughout all agents and services

### Tests ✅
- [x] 30 unit tests for `stack_detector.py`
- [x] Unit tests for evaluator agent
- [x] Integration test stub for docker executor
- [x] `pytest.ini` configuration

---

## 5. Infrastructure & Deployment

### GCP Resources
| Resource | Details |
|---|---|
| VM | `codesense-vm`, `e2-standard-2` (2 vCPU / 8 GB RAM) |
| Zone | `us-central1-a` |
| Static IP | `34.122.34.44` |
| Public URL | `https://34-122-34-44.sslip.io` |
| Container Registry | `gcr.io/project-9483dfc8-280f-4672-92d/codesense:latest` |
| Secrets | `GITHUB_TOKEN`, `MODEL_NAME` in Secret Manager |
| Estimated Cost | ~$53/month (fits within $300 free credits for ~5 months) |

### Docker Architecture on VM
```
VM Host
├── Docker daemon  (/var/run/docker.sock)
├── codesense container  (always running, port 8000)
│   └── mounts /var/run/docker.sock → spawns sibling containers
└── Sandbox containers (spun up per PR review, auto-deleted after)
    ├── python:3.12-slim     (cached)
    ├── node:20-slim         (cached)
    ├── golang:1.22-alpine   (cached)
    ├── maven:3.9-...        (cached)
    └── gradle:8-jdk21-...   (cached)
```

### Deployment Workflow
To deploy a code change:
```bash
bash deploy.sh
```
This:
1. Builds a linux/amd64 Docker image
2. Pushes it to GCR
3. SSHs into the VM, pulls the new image, and restarts the container

---

## 6. Configuration

### `codesense.yaml` (per-repo, committed in target repo)
```yaml
testing:
  command: "auto"  # "auto" = stack detector resolves command; or specify custom command

sandbox:
  timeout_seconds: 300
  memory_limit_mb: 1024
  cpu_limit: 1.0
  network_enabled: true
  cleanup_after_run: true
```

### Environment Variables (`.env` on VM via Secret Manager)
| Variable | Description |
|---|---|
| `GITHUB_TOKEN` | GitHub PAT with `repo` scope |
| `MODEL_NAME` | LLM model string (e.g. `openrouter/deepseek/deepseek-coder`) |
| `LOG_LEVEL` | Logging verbosity (default: `INFO`) |
| `TRUSTED_MODE` | Skip webhook signature verification (default: `true` for POC) |

---

## 7. Test Suite

```
tests/
├── unit/
│   ├── test_stack_detector.py   (30 tests — all passing)
│   └── test_evaluator.py
└── integration/
    └── test_docker_executor.py  (stub)
```

Run tests locally:
```bash
source venv/bin/activate
python -m pytest tests/ -v
```

---

## 8. What Is NOT Yet Implemented

### LLM-Powered Coder Agent ❌
The Coder agent currently generates a **deterministic placeholder patch** (`codesense_poc_marker.txt`) instead of an actual code fix. The real implementation would:
- Send the PR diff + test failures to an LLM (DeepSeek Coder, Claude, etc.)
- Receive a unified diff as output
- Apply the real fix to the repo

### Webhook Signature Verification ❌
Currently `TRUSTED_MODE=true` skips GitHub's HMAC signature check. Production would validate `X-Hub-Signature-256` headers.

### Persistent Job Queue ❌
The in-memory queue loses all pending jobs on container restart. A production system would use Redis or a database-backed queue.

### PR Comment Trigger on PR Events ❌
Currently only `issue_comment` events are handled. The system doesn't respond to PR open/push events automatically — only manual `@codesense` comments.

### Multi-Repo Support / Auth ❌
Currently uses a single `GITHUB_TOKEN` for all repos. Multi-tenant support would require per-repo token management.

### Observability Dashboard ❌
No metrics endpoint, no Grafana/Prometheus integration. Only structured JSON logs to stdout.

---

## 9. Current Project Stage

**Stage: Deployed POC (Proof of Concept)**

The full end-to-end pipeline is working in production:

```
GitHub Comment → Webhook → Queue → Hunter → Coder → Evaluator (Docker) → PR Comment + Draft PR
```

**What works today:**
- Receives live GitHub webhooks over HTTPS
- Detects changed files in a PR
- Auto-detects Python / Node / Go / Maven / Gradle stacks
- Runs sandbox containers (one per stack, in parallel)
- Posts a structured report back to the PR
- Creates a draft fix PR on GitHub

**What the POC doesn't do yet:**
- Generate real code fixes (Coder is a placeholder)
- Use an LLM for any reasoning

**Next milestone:** Replace the Coder agent's placeholder patch with a real LLM call to generate actual code fixes based on the test failure output from the Evaluator.

---

## 10. Known Issues & Limitations

| Issue | Status | Notes |
|---|---|---|
| Pytest exit code 5 on single-stack repos | Under investigation | Possibly a `PYTHONPATH` issue in sandbox; added `PYTHONPATH=/workspace` fix |
| Coder generates placeholder patch only | By design (POC) | Real LLM integration is next milestone |
| `codesense.yaml` `testing.command` not propagated to multi-stack executor | Known gap | Stack detector overrides with auto-detected command |
| In-memory queue lost on restart | Known limitation | Acceptable for POC; needs Redis for production |
| Single worker process (`--workers 1`) | Required | In-memory queue is process-local; can't scale horizontally |
| `google-cloud-sdk` was inside project directory | Fixed | Moved to `~/google-cloud-sdk/` |
| Docker image was built for arm64 (Mac M1) | Fixed | Now built with `--platform linux/amd64` |
