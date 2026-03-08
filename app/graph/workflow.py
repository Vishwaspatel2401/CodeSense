from __future__ import annotations

import time
from typing import Any

from app.graph.state import (
    ContextFile,
    EvaluatorLogs,
    GitPatch,
    PrimaryFile,
    TargetDossier,
    WorkflowResult,
    WorkflowState,
)


def build_initial_state(
    *, request_id: str, event_name: str, payload: dict[str, Any], max_attempts: int = 2
) -> WorkflowState:
    raw_issue = payload.get("issue")
    raw_repository = payload.get("repository")

    issue: dict[str, Any] = raw_issue if isinstance(raw_issue, dict) else {}
    repository: dict[str, Any] = (
        raw_repository if isinstance(raw_repository, dict) else {}
    )

    pr_number = int(issue.get("number", 0) or 0)
    repo_full_name = str(repository.get("full_name", "unknown/unknown"))

    return WorkflowState(
        request_id=request_id,
        bug_id=f"pr-{pr_number}",
        pr_number=pr_number,
        repo_full_name=repo_full_name,
        event_name=event_name,
        max_attempts=max_attempts,
    )


async def run_workflow(state: WorkflowState) -> WorkflowResult:
    state.current_stage = "hunter"
    state = await _run_timed_stage("hunter_completed", _hunter_node, state)

    while state.attempt_count < state.max_attempts:
        state.attempt_count += 1

        state.current_stage = "coder"
        state = await _run_timed_stage("coder_completed", _coder_node, state)

        state.current_stage = "evaluator"
        state = await _run_timed_stage("evaluator_completed", _evaluator_node, state)

        if state.final_status == "PASS":
            return WorkflowResult(state=state, success=True)

    state.final_status = "FAIL"
    return WorkflowResult(state=state, success=False)


async def _run_timed_stage(stage_key: str, handler, state: WorkflowState) -> WorkflowState:
    start = time.perf_counter()
    updated = await handler(state)
    updated.stage_timings[stage_key] = round((time.perf_counter() - start) * 1000, 2)
    return updated


async def _hunter_node(state: WorkflowState) -> WorkflowState:
    state.target_dossier = TargetDossier(
        bug_id=state.bug_id,
        primary_file=PrimaryFile(filepath="unknown", suspected_lines=[1, 1]),
        context_files=[
            ContextFile(filepath="unknown", relevance_summary="POC placeholder context")
        ],
        risk_level=3,
        hunter_analysis="POC hunter placeholder output.",
    )
    return state


async def _coder_node(state: WorkflowState) -> WorkflowState:
    state.git_patch = GitPatch(
        target_branch=f"codesense/pr-{state.pr_number}/{state.request_id[:8]}",
        patch_content="diff --git a/file b/file\n--- a/file\n+++ b/file\n",
        test_command_to_run="pytest -q",
    )
    return state


async def _evaluator_node(state: WorkflowState) -> WorkflowState:
    if state.attempt_count >= 2:
        state.final_status = "PASS"
        state.evaluator_logs = None
        return state

    state.final_status = "FAIL"
    state.evaluator_logs = EvaluatorLogs(
        status="FAIL",
        exit_code=1,
        stack_trace="POC simulated stack trace",
        evaluator_feedback="POC evaluator feedback placeholder.",
    )
    return state
