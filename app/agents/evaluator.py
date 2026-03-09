from __future__ import annotations

import logging

from app.config import file_config
from app.graph.state import EvaluatorLogs, WorkflowState

logger = logging.getLogger("codesense.evaluator")


def _is_patch_contract_valid(patch_content: str) -> bool:
    if not patch_content:
        return False
    lines = patch_content.splitlines()
    return bool(lines) and lines[0].startswith("diff --git ")


async def run_evaluator(state: WorkflowState) -> WorkflowState:
    configured_test_command = file_config.testing.command
    patch = state.git_patch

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
            },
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

    if patch.test_command_to_run != configured_test_command:
        state.final_status = "FAIL"
        state.evaluator_logs = EvaluatorLogs(
            status="FAIL",
            exit_code=4,
            stack_trace="Invalid test command policy violation.",
            evaluator_feedback=(
                "Evaluator policy: test_command_to_run mismatch. "
                f"Expected '{configured_test_command}'."
            ),
        )
        logger.warning(
            "Evaluator contract failure: test command mismatch",
            extra={
                "request_id": state.request_id,
                "bug_id": state.bug_id,
                "stage": "evaluator_output",
                "status": "failed",
                "data": {
                    "exit_code": state.evaluator_logs.exit_code,
                    "expected_test_command": configured_test_command,
                    "actual_test_command": patch.test_command_to_run,
                },
            },
        )
        return state

    if state.attempt_count >= state.max_attempts:
        state.final_status = "PASS"
        state.evaluator_logs = None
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
                },
            },
        )
        return state

    state.final_status = "FAIL"
    state.evaluator_logs = EvaluatorLogs(
        status="FAIL",
        exit_code=1,
        stack_trace="POC deterministic evaluator failure before final attempt.",
        evaluator_feedback="Evaluator simulated failure; reroute to coder.",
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
            },
        },
    )
    return state
