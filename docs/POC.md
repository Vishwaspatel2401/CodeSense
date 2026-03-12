
# CodeSense: Proof of Concept (POC) Plan (v1)

## 1. Scope Locked for This POC

This POC implements the architecture from `docs/Spec.md` with the following decisions finalized:

- Trigger only on Pull Request comments containing `@CodeSense`.
- Run in trusted mode for now (no webhook signature verification in POC).
- Use an in-process asynchronous queue (no Redis/Celery yet).
- Use a single model for all agents via one env var.
- Hunter analyzes only files in PR diff against `main`.
- Coder outputs unified diff patch; Evaluator applies the patch.
- `test_command_to_run` is constrained to one command loaded from project config.
- Retry loop is capped at 2 attempts.
- State is in-memory only for POC; Redis/SQLite noted as future upgrade.
- Results are posted as PR comments (no PR description update required).
- Structured logs include `request_id`, `bug_id`, and stage timings.
- Sandbox implementation for this POC uses the native Python Docker SDK (Option 1).

## 2. POC Architecture

### Components

- FastAPI webhook listener (`POST /webhook/github`)
- In-memory job queue + background worker loop
- LangGraph state machine (Hunter -> Coder -> Evaluator with fail loop)
- LiteLLM model client (single configured model)
- GitHub REST integration (branch creation, draft PR, PR comments)
- Native Docker SDK integration for sandbox validation

### Runtime Flow

1. GitHub PR comment webhook arrives.
2. Listener checks comment body contains `@CodeSense`.
3. Listener enqueues job and immediately returns `202`.
4. Worker starts graph execution with `request_id` and `bug_id`.
5. Hunter builds `Target_Dossier` from PR diff files only.
6. Coder creates unified patch + constrained `test_command_to_run`.
7. Evaluator applies patch, runs configured test command in Docker via Python SDK.
8. On failure, logs are returned to Coder (max 2 attempts total).
9. On success/final failure, post transparent summary comment on the original PR.

For queue & lifecycle worker refer docs/QueueWorker.md

## 3. Data Contracts

The Spec contracts are preserved as-is:

- Hunter -> Coder: `Target_Dossier`
- Coder -> Evaluator: `Git_Patch`
- Evaluator -> Coder: `Evaluator_Logs` on failure

POC adds these operational fields in graph state:

- `request_id: str`
- `pr_number: int`
- `repo_full_name: str`
- `attempt_count: int`
- `max_attempts: int = 2`
- `stage_timings: dict[str, float]`

## 4. Test Command Constraint Policy

`test_command_to_run` is not free-form. It must match a single configured command.

Proposed config file (`codesense.yaml`):

```yaml
testing:
	command: "pytest -q"
```

Rules:

- Coder must return exactly this command in `Git_Patch.test_command_to_run`.
- Evaluator enforces equality check before execution.
- If mismatch occurs, Evaluator returns FAIL with policy violation feedback.

## 5. Branch and PR Reporting Strategy

- Base work branch on PR head branch:
	- `codesense/pr-<number>/<request_id-short>`
- Commit patch + tests to this branch.
- Post a PR comment on the original PR including:
	- new branch name
	- compare URL
	- summary of changed files
	- test command used
	- pass/fail status
	- failure diagnostics if applicable

## 6. Logging and Observability

Use JSON structured logs for every stage:

- `timestamp`
- `level`
- `request_id`
- `bug_id`
- `stage`
- `duration_ms`
- `status`
- optional `error`

Minimum stages:

- `webhook_received`
- `job_enqueued`
- `hunter_completed`
- `coder_completed`
- `evaluator_completed`
- `pr_comment_posted`
- `job_finished`

Sandbox stages:

- `sandbox_prepare`
- `sandbox_patch_apply`
- `sandbox_test_run`
- `sandbox_cleanup`

Sandbox logs include timeout/error classification through `error_type` and `error_classification` fields.

## 7. POC Directory Skeleton

```text
codesense/
	app/
		main.py                 # FastAPI app and webhook route
		config.py               # env + codesense.yaml loading
		queue.py                # in-memory async queue
		logging.py              # structured logger setup
		graph/
			state.py              # Pydantic state/contracts
			workflow.py           # LangGraph wiring and retry routing
		agents/
			hunter.py
			coder.py
			evaluator.py
		integrations/
			github_api.py
			llm.py
		services/
			webhook_parser.py
			pr_reporter.py
			docker_executor.py
	codesense.yaml            # constrained test command
	.env.example
	requirements.txt
```

## 8. Build Order (Implementation Sequence)

1. Create config, logging, and FastAPI webhook endpoint.
2. Implement in-memory queue and background worker lifecycle.
3. Implement webhook filter for `@CodeSense` PR comments.
4. Add graph state models and retry control (`max_attempts=2`).
5. Implement Hunter using PR diff file list only.
6. Implement Coder output schema and patch generation contract.
7. Implement Evaluator patch apply + constrained test execution check.
8. Add PR comment reporter for success/failure transparency.
9. Add structured timing logs for each stage.
10. Document future upgrades (signature verification, Redis/SQLite, sandbox limits).

## 9. Deferred Items (Not in This POC)

- Webhook signature verification (`X-Hub-Signature-256`)
- Persistent queue/state storage (Redis/SQLite)
- Strict sandbox hardening beyond current resource/network config (seccomp/rootless/isolated host)
- Secondary PR automation beyond branch + report comment

## 10. Host Prerequisites

For Option 1 (native Docker SDK) the host must have:

- Docker Engine installed and running.
- Current user allowed to access Docker daemon (`docker` group or equivalent).
- GitHub token configured for PR metadata and reporting actions.