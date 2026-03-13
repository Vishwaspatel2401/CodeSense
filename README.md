# CodeSense

## POC Quickstart (Webhook Hello World)

This repository now includes a minimal FastAPI webhook service for the first POC milestone.

### Host prerequisites

- Docker Engine installed and running (`docker info` succeeds).
- User has permission to access Docker daemon.
- GitHub Personal Access Token (classic) configured in `.env` for PR file reads/comments/branch and draft PR creation.

### 1. Install dependencies

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
```

Set `GITHUB_TOKEN` in `.env` before running webhook flows against real repositories.

Token details (important):

- Use a **GitHub Personal Access Token (classic)**, not a fine-grained token.
- Create it at: GitHub -> Settings -> Developer settings -> Personal access tokens -> Tokens (classic).
- Required scopes:
  - `repo` for private repositories.
  - `public_repo` is sufficient only if you will access public repositories only.
- Keep this token server-side only; do not expose it in client code or logs.

### 3. Run FastAPI locally

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 4. Verify local endpoints

```bash
curl http://localhost:8000/health
```

### 5. Expose to GitHub with a tunnel

```bash
ngrok http 8000
```

Use the HTTPS URL from ngrok as your webhook URL:

`https://<ngrok-id>.ngrok-free.app/webhook/github`

### 6. Configure GitHub webhook

- Repo Settings -> Webhooks -> Add webhook
- Content type: `application/json`
- Event: `Issue comments`
- URL: ngrok endpoint above

### 7. Trigger it from a PR comment

Comment on a Pull Request with:

`@CodeSense hello`

The webhook response returns a hello-world style acceptance payload when:

- event is `issue_comment`
- comment belongs to a PR
- body contains `@CodeSense`

Evaluator runtime note:

- Sandbox execution is implemented via the native Python Docker SDK (`docker` package).
- Current `codesense.yaml` test command disables pytest cache/bytecode writes for stable cleanup on mounted temp workspaces.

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