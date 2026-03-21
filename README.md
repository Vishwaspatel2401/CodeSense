# CodeSense

## POC Quickstart

FastAPI webhook (`/webhook/github`), Hunter → Coder → Evaluator workflow, optional React dashboard, and JSON job persistence under `assets/` (see `.gitignore`).

### Host prerequisites

- **Docker Desktop** (or Docker Engine) running — required for the **evaluator** (test containers) and for **`docker compose`** below.
- **GitHub Personal Access Token (classic)** in `.env` for PR reads, comments, branches, and draft PRs.
- **Node.js 18+** if you use the dashboard (`frontend/`).

### 1. Install Python dependencies (optional if you only use Docker for the API)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
```

Set `GITHUB_TOKEN`. Add `OPENROUTER_API_KEY` if you want LLM-backed Hunter/Coder/Evaluator paths.

Optional observability flag:

- `AGENT_IO_LOG_ENABLED=true` writes human-readable Hunter/Coder/Evaluator inputs+outputs to `logs/agent_io.log` (override via `AGENT_IO_LOG_FILE`).
- Demo mode: set `FORCE_DEMO_PATCH=true` and `DEMO_PATCH_FILE=assets/demo.patch` to force Coder to emit a fixed patch from disk (bypasses LLM patch generation).

Token details:

- Use a **classic** PAT (not fine-grained) unless you adapt the integration.
- Scopes: `repo` (private) or `public_repo` (public only).
- Never commit `.env` or paste tokens in issues/chat.

### 3. Run the API

**Option A — Docker (recommended, matches production socket + volumes):**

```bash
docker compose up --build
```

Uses [`docker-compose.yml`](docker-compose.yml):

- **API:** **http://127.0.0.1:8000** (use this URL for **ngrok** / GitHub webhooks).
- **Dashboard:** **http://127.0.0.1:8080** (nginx-built SPA; proxies `/api` and `/events` to the API container).
- `./assets` → `/app/assets` for [`assets/storage.json`](assets/) job persistence; Docker socket mounted for the evaluator.

**Option B — Uvicorn on the host:**

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 4. Dashboard

Details: **[docs/FRONTEND.md](docs/FRONTEND.md)** (Vite proxy, Docker/nginx, Tailwind, routes).

If you use **Docker Compose** (above), open **http://127.0.0.1:8080** — no separate step.

**Optional — Vite dev server** (hot reload while editing React):

```bash
cd frontend && npm install && npm run dev
```

Open **http://127.0.0.1:5173** — Vite proxies `/api` and `/events` to **http://127.0.0.1:8000**.

### 5. Health check

```bash
curl http://localhost:8000/health
```

### 6. Expose to GitHub (ngrok)

```bash
ngrok http 8000
```

Webhook URL:

`https://<ngrok-id>.ngrok-free.app/webhook/github`

### 7. GitHub webhook

- Repo **Settings → Webhooks → Add webhook**
- **Content type:** `application/json`
- **Events:** *Issue comments* (or a wider set; non-matching events are ignored)
- **URL:** ngrok URL above

### 8. Trigger

Comment on a **pull request** with **`@CodeSense`** in the body (case-insensitive).

Evaluator note: sandbox runs use the **Python Docker SDK** against the host daemon (`docker` package, socket mount in compose).

## The Architectural Pillars

- MCP (Model Context Protocol): The "Sensory System." It provides standardized access to the local file system, GitHub API, and Docker logs.

- RAG (Retrieval-Augmented Generation): The "Long-term Memory." It indexes the repo so agents understand dependencies across files.

- A2A (Agent-to-Agent): The "Cognitive Loop." The Hunter, Coder, and Evaluator pass messages and JSON payloads to solve the task.

### 1. The Hunter (Discovery Agent)

- Primary Tool: MCP-Search & RAG.

- Role: Performs a semantic audit. It doesn't just look for "todo" comments; it queries the Vector DB for patterns like "vulnerable authentication patterns" or "resource leaks."

- Output: A "Target Dossier" (JSON) containing:

  - The specific line/file of the bug.

  - Related files (discovered via RAG).

  - Risk Level (1-10).

### 2. The Coder (Synthesis Agent)

 - Primary Tool: MCP-Write & A2A.

 - Role: Receives the dossier. It uses the RAG context to ensure the fix is "thread-safe" or follows the project's specific coding style.

 - Self-Correction: If the Evaluator sends back an error, the Coder updates its prompt with the error log and attempts a rewrite.

 - Output: A Git Patch and a Unit Test specifically designed to fail before the fix and pass after.

### 3. The Evaluator (Validation Agent)

 - Primary Tool: MCP-Docker & GitHub API.

 - Role: The Gatekeeper. It spins up a Docker container (via MCP) to run the build.

 - Logic:

   - FAIL: Sends the stack trace back to the Coder (A32A Loop).

   - PASS: Commits the code, pushes the branch, and opens the Pull Request with an AI-generated summary of the fix.

 - Output: A verified GitHub Pull Request Link.
