from __future__ import annotations

import logging

from app.config import file_config, settings
from app.events import record_event
from app.graph.state import EvaluatorLogs, WorkflowState
from app.integrations.github_api import resolve_token
from app.integrations.llm_client import LLMClientError, OpenRouterClient
from app.services.docker_executor import execute_patch_in_sandbox

logger = logging.getLogger("codesense.evaluator")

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


async def run_evaluator(state: WorkflowState) -> WorkflowState:
    configured_test_command = file_config.testing.command
    sandbox_config = file_config.sandbox
    patch = state.git_patch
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

    # Sandbox resolves test commands (patch → LLM on repo YAML if configured → codesense.yaml → stack detector).
    # We only reject if the command is completely empty.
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

    await record_event(
        state.request_id,
        "evaluator",
        "thinking",
        data={
            "message": "Running clone + patch apply + tests (Docker; optional LLM on repo YAML).",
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
    )

    if sandbox_result.success:
        state.final_status = "PASS"
        state.evaluator_logs = None
        out = _truncate_log(sandbox_result.stdout or "")
        err = _truncate_log(sandbox_result.stderr or "")
        await record_event(
            state.request_id,
            "evaluator",
            "sandbox_log",
            data={
                "success": True,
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
                "status": "passed",
                "data": {
                    "attempt_count": state.attempt_count,
                    "result": "PASS",
                    "test_command": patch.test_command_to_run,
                    "exit_code": sandbox_result.exit_code,
                    "duration_ms": sandbox_result.duration_ms,
                },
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

    llm_summary: str | None = None
    llm: OpenRouterClient | None = None
    if settings.openrouter_api_key:
        llm = OpenRouterClient(
            model_name=settings.model_name,
            api_key=settings.openrouter_api_key.get_secret_value(),
        )
    trace_for_llm = combined_trace
    if len(trace_for_llm) > settings.max_prompt_stack:
        trace_for_llm = trace_for_llm[: settings.max_prompt_stack - 15] + "\n...<truncated>"
    if llm is not None:
        try:
            llm_summary = await llm.complete_text(
                request_id=state.request_id,
                bug_id=state.bug_id,
                system_prompt=(
                    "Summarize this test failure for a coding agent revising a patch. "
                    "Be concise; do not invent paths or line numbers not in the log."
                ),
                user_prompt=(
                    f"exit_code={sandbox_result.exit_code} test_command={patch.test_command_to_run} "
                    f"error_type={sandbox_result.error_type}\n\n{trace_for_llm}"
                ),
                timeout_seconds=60,
                max_tokens=1500,
                temperature=0.1,
            )
            await record_event(
                state.request_id,
                "evaluator",
                "thinking",
                data={
                    "message": "OpenRouter failure summary (for Coder retry)",
                    "openrouter_failure_summary": _truncate_log(llm_summary or ""),
                },
            )
        except LLMClientError:
            logger.warning(
                "Evaluator LLM summary failed",
                extra={"request_id": state.request_id, "bug_id": state.bug_id},
            )

    state.evaluator_logs = EvaluatorLogs(
        status="FAIL",
        exit_code=sandbox_result.exit_code,
        stack_trace=combined_trace,
        evaluator_feedback=feedback,
        llm_summary_for_coder=llm_summary,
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
    return state
