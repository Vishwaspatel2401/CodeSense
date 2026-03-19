from __future__ import annotations

import time
from typing import Any

from app.agents import run_coder, run_evaluator, run_hunter
from app.graph.state import WorkflowResult, WorkflowState


def build_initial_state(
    *,
    request_id: str,
    event_name: str,
    payload: dict[str, Any],
    max_attempts: int = 2,
    installation_id: int | None = None,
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
        installation_id=installation_id,
    )


async def run_workflow(state: WorkflowState) -> WorkflowResult:
    state.current_stage = "hunter"
    state = await _run_timed_stage("hunter_completed", _hunter_node, state)

    while state.attempt_count < state.max_attempts:
        state.attempt_count += 1

        state.current_stage = "coder"
        state = await _run_timed_stage(
            "coder_completed",
            _coder_node,
            state,
            detail_stage_key=f"coder_attempt_{state.attempt_count}_completed",
        )
        if state.final_status == "FAIL":
            return WorkflowResult(state=state, success=False)

        state.current_stage = "evaluator"
        state = await _run_timed_stage(
            "evaluator_completed",
            _evaluator_node,
            state,
            detail_stage_key=f"evaluator_attempt_{state.attempt_count}_completed",
        )

        if state.final_status == "PASS":
            return WorkflowResult(state=state, success=True)

    state.final_status = "FAIL"
    return WorkflowResult(state=state, success=False)


async def _run_timed_stage(
    stage_key: str,
    handler,
    state: WorkflowState,
    detail_stage_key: str | None = None,
) -> WorkflowState:
    start = time.perf_counter()
    updated = await handler(state)
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    updated.stage_timings[stage_key] = elapsed_ms
    if detail_stage_key:
        updated.stage_timings[detail_stage_key] = elapsed_ms
    return updated


async def _hunter_node(state: WorkflowState) -> WorkflowState:
    return await run_hunter(state)


async def _coder_node(state: WorkflowState) -> WorkflowState:
    return await run_coder(state)


async def _evaluator_node(state: WorkflowState) -> WorkflowState:
    return await run_evaluator(state)
