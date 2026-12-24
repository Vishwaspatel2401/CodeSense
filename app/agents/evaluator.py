from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.agent_io_log import log_agent_io
from app.config import SandboxConfig, file_config, settings
from app.events import record_event
from app.graph.state import EvaluatorLogs, GitPatch, TestedChange, WorkflowState
from app.integrations.github_api import resolve_token
from app.integrations.llm_client import LLMClientError, OpenRouterClient
from app.services.docker_executor import execute_patch_in_sandbox

logger = logging.getLogger("codesense.evaluator")

_MAX_PLAN_STEPS = 12
_MAX_STEP_RUN = 4000


class _PlanStep(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    run: str = Field(min_length=1, max_length=_MAX_STEP_RUN)


class _PlanPayload(BaseModel):
    steps: list[_PlanStep] = Field(min_length=1, max_length=_MAX_PLAN_STEPS)
    rationale: str = ""


class _FailureGuidePayload(BaseModel):
    instructions_for_coder: str = ""
    summary_for_coder: str = ""


def _truncate_log(text: str, cap: int | None = None) -> str:
    limit = cap if cap is not None else settings.stream_log_max_chars
    if len(text) <= limit:
        return text
    return text[: limit - 24] + "\n...<truncated>"


def _is_patch_contract_valid(patch_content: str) -> bool:
    if not patch_content:
        return False
    lines = patch_content.splitlines()
    return bool(lines) and lines[0].startswith("diff --git ")


def _extract_json_object(text: str) -> dict[str, Any] | None:
    t = text.strip()
    if t.startswith("```"):
        lines = t.split("\n")
        lines = lines[1:] if lines else lines
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        t = "\n".join(lines).strip()
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(t[start : end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _workflow_context(state: WorkflowState) -> dict[str, Any]:
    dossier = state.target_dossier
    return {
        "repo_full_name": state.repo_full_name,
        "pr_number": state.pr_number,
        "attempt": state.attempt_count,
        "primary_file": dossier.primary_file.model_dump() if dossier else None,
        "context_files": [c.model_dump() for c in dossier.context_files]
        if dossier
        else [],
        "hunter_analysis": dossier.hunter_analysis if dossier else None,
    }


async def _llm_sandbox_run_plan(
    state: WorkflowState,
    sandbox: SandboxConfig,
    test_command: str,
    llm: OpenRouterClient,
) -> list[tuple[str, str]] | None:
    """Returns ordered (step_id, shell) or None to fall back to legacy stack detection in Docker."""
    cap = settings.max_prompt_pr_diff
    bundle = (state.pr_head_file_bundle or "").strip()
    if bundle and len(bundle) > min(120_000, cap - 10_000):
        bundle = bundle[: min(120_000, cap - 10_000) - 24] + "\n...<truncated>\n"
    diff = (state.pr_diff or "").strip()
    room = max(4_000, cap - len(bundle) - 14_000)
    if len(diff) > room:
        diff = diff[: room - 24] + "\n...<truncated>\n"

    ctx = json.dumps(_workflow_context(state), separators=(",", ":"))[:10_000]
    user = (
        f"Docker image: {sandbox.image}\n"
        f"test_command hint: {test_command!r}\n"
        f"setup_command (host config): {sandbox.setup_command!r}\n\n"
        f"Workflow context:\n{ctx}\n\n"
        f"PR head file bundle (paths the coder used; tree is patched):\n{bundle}\n\n"
        f"GitHub PR diff / path list:\n{diff}\n\n"
        "The repo at /workspace/repo is already checked out at PR HEAD and the coder's unified diff "
        "has been applied (`git apply`). Output shell steps for setup/tests only — do not re-apply the patch.\n"
        "All steps run twice, on the code without the patch and then with it, and the pytest results "
        "are compared. Only tests already in the repo count: do not create or edit test files. Run "
        "pytest once per step, and do not hide failures (no `|| true`, no pipes).\n"
        'Reply JSON only: {"steps":[{"id":"setup","run":"..."},{"id":"test","run":"..."}],"rationale":"..."}\n'
        f"Each `run`: `set -e`, cwd `/workspace/repo`. Max {_MAX_PLAN_STEPS} steps; "
        f"each run ≤ {_MAX_STEP_RUN} chars. Run install/dependency steps before tests when needed.\n"
        "Python: after `pip install -r requirements.txt` (and/or `pip install pytest`), use "
        "`python -m pytest …` — not bare `pytest` — so tests run with the same interpreter pip used."
    )
    try:
        raw = await llm.complete_text(
            request_id=state.request_id,
            bug_id=state.bug_id,
            system_prompt=(
                "Output JSON only: `steps` (array of {id, run}) and `rationale`. "
                "Shell runs Linux in Docker. For Python tests prefer `python -m pytest` after pip installs. "
                "No markdown."
            ),
            user_prompt=user,
            timeout_seconds=120,
            max_tokens=4096,
            temperature=0.1,
        )
    except LLMClientError as exc:
        logger.warning("Sandbox plan LLM failed: %s", exc)
        return None
    data = _extract_json_object(raw)
    if not data:
        return None
    try:
        plan = _PlanPayload.model_validate(data)
    except ValidationError as exc:
        logger.warning("Sandbox plan JSON invalid: %s", exc)
        return None
    return [(s.id, s.run) for s in plan.steps]


_CODER_PATCH_APPLY_CONTRACT = (
    "The coding agent replies with a raw unified diff. CodeSense strips markdown fences, keeps from "
    "the first `diff --git`, may promote a mistaken ` diff --git` to a real header, may resync `@@` "
    "counts vs the hunk body, may rewrite bogus `--- /dev/null` adds using the head bundle, may fix "
    "some trailing-whitespace mismatches, drops invalid file blocks, then runs `git apply --check` "
    "and `git apply` in `/workspace/repo` on a clone at the PR **HEAD** commit (not the merge base). "
    "Paths and `-`/context lines must still match that tree. The GitHub base→head PR excerpt is not "
    "the apply baseline — do not tell the coder to copy context from it."
)

# What the evaluator LLM must NOT tell the coder (it cannot run git/read the repo itself).
_EVALUATOR_CODER_INSTRUCTION_CONTRACT = (
    "instructions_for_coder must match how the coding agent actually works:\n"
    "- It does **not** fetch commits, clone, or `git show` — it only has the **Current file contents "
    "at PR head** block (and PR excerpt for paths/intent) in its **next** CodeSense user prompt. "
    "Tell it to take **every** `-` and context line from that block **verbatim** (including "
    "**trailing spaces**).\n"
    "- Do **not** say: fetch / checkout / read the file from GitHub / look at the commit — use wording "
    "like: align the patch with the head snapshot CodeSense already puts in your prompt.\n"
    "- If apply failed at line 1: common causes are extra trailing space on `-` lines, wrong "
    "`--- /dev/null` for a file that already exists at HEAD, or copying context from the base→head "
    "excerpt instead of the head bundle.\n"
    "- Keep guidance concrete: which path, what likely mismatch, what to change in the unified diff."
)


async def _llm_failure_guidance(
    state: WorkflowState,
    patch: GitPatch,
    *,
    exit_code: int,
    error_type: str | None,
    trace: str,
    failed_step_id: str | None,
    llm: OpenRouterClient,
) -> _FailureGuidePayload | None:
    tail = trace[-settings.max_prompt_stack :]
    step_note = f"failed_step_id={failed_step_id!r}\n" if failed_step_id else ""
    preview_lines = patch.patch_content.splitlines()[:60]
    patch_preview = _truncate_log("\n".join(preview_lines), cap=3800)
    user = (
        f"{step_note}exit_code={exit_code}\nerror_type={error_type!r}\n"
        f"test_command_hint={patch.test_command_to_run!r}\n\n"
        f"{_CODER_PATCH_APPLY_CONTRACT}\n\n"
        f"{_EVALUATOR_CODER_INSTRUCTION_CONTRACT}\n\n"
        f"Unified diff after server normalization (first lines):\n{patch_preview}\n\n"
        f"Workflow:\n{json.dumps(_workflow_context(state), separators=(',', ':'))[:8000]}\n\n"
        f"Log tail:\n{tail}\n\n"
        "Reply JSON only: "
        '{"instructions_for_coder":"…","summary_for_coder":"…"}\n'
        "instructions_for_coder: actionable edits to the **next** unified diff only. The coder’s next "
        "CodeSense user message includes **Current file contents at PR head** — instruct it to match "
        "that snapshot verbatim (not generic fetch/checkout). Match paths, "
        "verbatim `-`/context, `@@` counts, column-0 `diff --git`; cite log lines. Prefer patch/apply "
        "errors over test noise. summary_for_coder: one line. No invented files or errors."
    )
    try:
        raw = await llm.complete_text(
            request_id=state.request_id,
            bug_id=state.bug_id,
            system_prompt=(
                "You guide a coding agent that outputs git unified diffs; `git apply` runs on PR HEAD "
                "in CodeSense's sandbox. The agent cannot run git or fetch — it only sees a PR-head "
                "file snapshot in its next prompt. Your instructions_for_coder must say how to fix the "
                "diff (verbatim context, /dev/null, trailing spaces), not 'fetch the file from the commit'. "
                "JSON only: instructions_for_coder, summary_for_coder."
            ),
            user_prompt=user,
            timeout_seconds=90,
            max_tokens=2048,
            temperature=0.1,
        )
    except LLMClientError:
        return None
    data = _extract_json_object(raw)
    if not data:
        return None
    try:
        return _FailureGuidePayload.model_validate(data)
    except ValidationError:
        return None


async def run_evaluator(state: WorkflowState) -> WorkflowState:
    configured_test_command = file_config.testing.command
    sandbox_config = file_config.sandbox
    patch = state.git_patch
    state.tested_change = None
    state.verdict_reason = None
    state.fixed_tests = []
    token = await resolve_token(state.installation_id)

    logger.info(
        "Evaluator input",
        extra={
            "request_id": state.request_id,
            "bug_id": state.bug_id,
            "stage": "evaluator_input",
            "status": "received",
            "data": {
                "attempt_count": state.attempt_count,
                "git_patch_present": patch is not None,
                "configured_test_command": configured_test_command,
                "sandbox_image": sandbox_config.image,
            },
        },
    )
    log_agent_io(
        agent="evaluator",
        direction="input",
        request_id=state.request_id,
        bug_id=state.bug_id,
        payload={
            "attempt_count": state.attempt_count,
            "configured_test_command": configured_test_command,
            "sandbox_image": sandbox_config.image,
            "timeout_seconds": sandbox_config.timeout_seconds,
            "network_enabled": sandbox_config.network_enabled,
            "git_patch_present": patch is not None,
            "patch_preview": (patch.patch_content[:4000] if patch else None),
            "test_command_to_run": (patch.test_command_to_run if patch else None),
        },
    )

    await record_event(
        state.request_id,
        "evaluator",
        "thinking",
        data={
            "message": "Validating patch and preparing Docker sandbox run.",
            "attempt": state.attempt_count,
        },
    )

    if patch is None:
        state.final_status = "FAIL"
        state.evaluator_logs = EvaluatorLogs(
            status="FAIL",
            exit_code=2,
            stack_trace="Missing GitPatch before evaluator stage.",
            evaluator_feedback="Evaluator fail-fast: GitPatch is missing.",
        )
        logger.error(
            "Evaluator fail-fast: missing patch",
            extra={
                "request_id": state.request_id,
                "bug_id": state.bug_id,
                "stage": "evaluator_output",
                "status": "failed",
                "error": "Missing git_patch",
                "data": {
                    "exit_code": state.evaluator_logs.exit_code,
                    "feedback": state.evaluator_logs.evaluator_feedback,
                },
            },
        )
        return state

    if not _is_patch_contract_valid(patch.patch_content):
        state.final_status = "FAIL"
        state.evaluator_logs = EvaluatorLogs(
            status="FAIL",
            exit_code=3,
            stack_trace="Invalid patch format: missing unified diff header.",
            evaluator_feedback="Evaluator policy: patch_content must start with 'diff --git'.",
        )
        logger.warning(
            "Evaluator contract failure: invalid patch format",
            extra={
                "request_id": state.request_id,
                "bug_id": state.bug_id,
                "stage": "evaluator_output",
                "status": "failed",
                "data": {
                    "exit_code": state.evaluator_logs.exit_code,
                    "feedback": state.evaluator_logs.evaluator_feedback,
                    "patch_header": patch.patch_content.splitlines()[:1],
                },
            },
        )
        return state

    if not patch.test_command_to_run or not patch.test_command_to_run.strip():
        state.final_status = "FAIL"
        state.evaluator_logs = EvaluatorLogs(
            status="FAIL",
            exit_code=4,
            stack_trace="Empty test command.",
            evaluator_feedback="Evaluator policy: test_command_to_run must not be empty.",
        )
        logger.warning(
            "Evaluator contract failure: empty test command",
            extra={
                "request_id": state.request_id,
                "bug_id": state.bug_id,
                "stage": "evaluator_output",
                "status": "failed",
                "data": {
                    "exit_code": state.evaluator_logs.exit_code,
                    "configured_test_command": configured_test_command,
                    "actual_test_command": patch.test_command_to_run,
                },
            },
        )
        return state

    llm: OpenRouterClient | None = None
    if settings.openrouter_api_key:
        llm = OpenRouterClient(
            model_name=settings.model_name,
            api_key=settings.openrouter_api_key.get_secret_value(),
        )

    llm_plan_steps: list[tuple[str, str]] | None = None
    if llm is not None:
        await record_event(
            state.request_id,
            "evaluator",
            "thinking",
            data={"message": "LLM: building sandbox command plan (steps for container)."},
        )
        llm_plan_steps = await _llm_sandbox_run_plan(
            state, sandbox_config, patch.test_command_to_run, llm
        )
        if llm_plan_steps:
            await record_event(
                state.request_id,
                "evaluator",
                "thinking",
                data={
                    "message": f"LLM sandbox plan: {len(llm_plan_steps)} step(s).",
                    "plan_step_ids": [s[0] for s in llm_plan_steps],
                },
            )

    await record_event(
        state.request_id,
        "evaluator",
        "thinking",
        data={
            "message": "Running clone + patch, then the tests without and with the patch (Docker).",
        },
    )

    sandbox_result = await execute_patch_in_sandbox(
        request_id=state.request_id,
        bug_id=state.bug_id,
        repo_full_name=state.repo_full_name,
        pr_number=state.pr_number,
        patch_content=patch.patch_content,
        test_command=patch.test_command_to_run,
        sandbox=sandbox_config,
        github_token=token,
        llm_plan_steps=llm_plan_steps,
    )

    if sandbox_result.success:
        state.fixed_tests = sandbox_result.fixed_tests
        state.final_status = "PASS" if state.fixed_tests else "UNVERIFIED"
        state.verdict_reason = sandbox_result.unverified_reason
        state.evaluator_logs = None
        if sandbox_result.changed_files is not None and sandbox_result.head_sha:
            state.tested_change = TestedChange(
                head_sha=sandbox_result.head_sha,
                head_ref=sandbox_result.head_ref,
                head_repo_full_name=sandbox_result.head_repo_full_name,
                files=sandbox_result.changed_files,
            )
        out = _truncate_log(sandbox_result.stdout or "")
        err = _truncate_log(sandbox_result.stderr or "")
        await record_event(
            state.request_id,
            "evaluator",
            "sandbox_log",
            data={
                "success": True,
                "verdict": state.final_status,
                "reason": state.verdict_reason,
                "exit_code": sandbox_result.exit_code,
                "duration_ms": sandbox_result.duration_ms,
                "stdout": out,
                "stderr": err,
            },
        )
        logger.info(
            "Evaluator output",
            extra={
                "request_id": state.request_id,
                "bug_id": state.bug_id,
                "stage": "evaluator_output",
                "status": state.final_status.lower(),
                "data": {
                    "attempt_count": state.attempt_count,
                    "result": state.final_status,
                    "test_command": patch.test_command_to_run,
                    "exit_code": sandbox_result.exit_code,
                    "duration_ms": sandbox_result.duration_ms,
                },
            },
        )
        log_agent_io(
            agent="evaluator",
            direction="output",
            request_id=state.request_id,
            bug_id=state.bug_id,
            payload={
                "status": state.final_status.lower(),
                "attempt_count": state.attempt_count,
                "result": state.final_status,
                "exit_code": sandbox_result.exit_code,
                "duration_ms": sandbox_result.duration_ms,
                "test_command": patch.test_command_to_run,
                "stdout": sandbox_result.stdout or "",
                "stderr": sandbox_result.stderr or "",
            },
        )
        return state

    state.final_status = "FAIL"
    combined_trace = "\n".join(
        chunk for chunk in [sandbox_result.stderr, sandbox_result.stdout] if chunk
    ) or "Sandbox failed without stdout/stderr output."
    feedback = (
        sandbox_result.error_message
        or "Sandbox execution failed; inspect stack trace for details."
    )

    out_fail = _truncate_log(sandbox_result.stdout or "")
    err_fail = _truncate_log(sandbox_result.stderr or "")
    await record_event(
        state.request_id,
        "evaluator",
        "sandbox_log",
        data={
            "success": False,
            "exit_code": sandbox_result.exit_code,
            "duration_ms": sandbox_result.duration_ms,
            "error_type": sandbox_result.error_type,
            "stdout": out_fail,
            "stderr": err_fail,
        },
    )

    guide: _FailureGuidePayload | None = None
    if llm is not None:
        await record_event(
            state.request_id,
            "evaluator",
            "thinking",
            data={"message": "LLM: guidance for coder from evaluator (failure)."},
        )
        guide = await _llm_failure_guidance(
            state,
            patch,
            exit_code=sandbox_result.exit_code,
            error_type=sandbox_result.error_type,
            trace=combined_trace,
            failed_step_id=sandbox_result.failed_step_id,
            llm=llm,
        )
        if guide:
            await record_event(
                state.request_id,
                "evaluator",
                "thinking",
                data={
                    "message": "Evaluator LLM guidance ready for Coder retry.",
                    "evaluator_instructions_preview": _truncate_log(
                        guide.instructions_for_coder or "", cap=4000
                    ),
                },
            )

    summary = (guide.summary_for_coder if guide else None) or None
    instructions = (guide.instructions_for_coder if guide else None) or None

    state.evaluator_logs = EvaluatorLogs(
        status="FAIL",
        exit_code=sandbox_result.exit_code,
        stack_trace=combined_trace,
        evaluator_feedback=feedback,
        llm_summary_for_coder=summary or instructions,
        evaluator_instructions_for_coder=instructions,
    )
    logger.info(
        "Evaluator output",
        extra={
            "request_id": state.request_id,
            "bug_id": state.bug_id,
            "stage": "evaluator_output",
            "status": "failed",
            "data": {
                "attempt_count": state.attempt_count,
                "result": "FAIL",
                "exit_code": state.evaluator_logs.exit_code,
                "feedback": state.evaluator_logs.evaluator_feedback,
                "error_type": sandbox_result.error_type,
                "duration_ms": sandbox_result.duration_ms,
            },
        },
    )
    log_agent_io(
        agent="evaluator",
        direction="output",
        request_id=state.request_id,
        bug_id=state.bug_id,
        payload={
            "status": "failed",
            "attempt_count": state.attempt_count,
            "result": "FAIL",
            "exit_code": sandbox_result.exit_code,
            "duration_ms": sandbox_result.duration_ms,
            "error_type": sandbox_result.error_type,
            "error_classification": sandbox_result.error_classification,
            "feedback": feedback,
            "failed_step_id": sandbox_result.failed_step_id,
            "stdout": sandbox_result.stdout or "",
            "stderr": sandbox_result.stderr or "",
            "llm_summary_for_coder": state.evaluator_logs.llm_summary_for_coder,
            "evaluator_instructions_for_coder": state.evaluator_logs.evaluator_instructions_for_coder,
        },
    )
    return state
