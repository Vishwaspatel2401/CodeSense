from __future__ import annotations

import asyncio
import time
from typing import Any

from app.agents import run_coder, run_evaluator, run_hunter
from app.events import record_event
from app.graph.state import WorkflowResult, WorkflowState
from app.services.docker_executor import recycle_job_sandbox_after_failed_evaluator_attempt
from app.store import job_store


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


async def _sync_job_snapshot(state: WorkflowState) -> None:
    job_store.update(
        state.request_id,
        current_stage=state.current_stage,
        final_status=state.final_status,
        state=state.model_copy(deep=True),
    )


async def run_workflow(state: WorkflowState) -> WorkflowResult:
    await record_event(
        state.request_id,
        "hunter",
        "stage_start",
        data={"stage": "hunter"},
    )
    state.current_stage = "hunter"
    await _sync_job_snapshot(state)
    state = await _run_timed_stage("hunter_completed", _hunter_node, state)
    await record_event(
        state.request_id,
        "hunter",
        "stage_complete",
        data={
            "timing_key": "hunter_completed",
            "timing_ms": state.stage_timings.get("hunter_completed"),
        },
    )
    await _sync_job_snapshot(state)

    while state.attempt_count < state.max_attempts:
        state.attempt_count += 1

        await record_event(
            state.request_id,
            "coder",
            "stage_start",
            data={"stage": "coder", "attempt": state.attempt_count},
        )
        state.current_stage = "coder"
        await _sync_job_snapshot(state)
        state = await _run_timed_stage(
            "coder_completed",
            _coder_node,
            state,
            detail_stage_key=f"coder_attempt_{state.attempt_count}_completed",
        )
        await record_event(
            state.request_id,
            "coder",
            "stage_complete",
            data={
                "attempt": state.attempt_count,
                "timing_ms": state.stage_timings.get(
                    f"coder_attempt_{state.attempt_count}_completed"
                ),
                "final_status_after": state.final_status,
            },
        )
        await _sync_job_snapshot(state)
        if state.final_status == "FAIL":
            return WorkflowResult(state=state, success=False)

        await record_event(
            state.request_id,
            "evaluator",
            "stage_start",
            data={"stage": "evaluator", "attempt": state.attempt_count},
        )
        state.current_stage = "evaluator"
        await _sync_job_snapshot(state)
        state = await _run_timed_stage(
            "evaluator_completed",
            _evaluator_node,
            state,
            detail_stage_key=f"evaluator_attempt_{state.attempt_count}_completed",
        )
        await record_event(
            state.request_id,
            "evaluator",
            "stage_complete",
            data={
                "attempt": state.attempt_count,
                "timing_ms": state.stage_timings.get(
                    f"evaluator_attempt_{state.attempt_count}_completed"
                ),
                "final_status_after": state.final_status,
            },
        )
        await _sync_job_snapshot(state)

        if state.final_status == "PASS":
            return WorkflowResult(state=state, success=True)
        if state.final_status == "UNVERIFIED":
            # Another attempt can't help: the repo has no test that shows the bug.
            return WorkflowResult(state=state, success=False)

        if state.attempt_count < state.max_attempts:
            await record_event(
                state.request_id,
                "workflow",
                "thinking",
                data={
                    "message": "Evaluator failed — recycling Docker job sandbox "
                    "(restart + remove) before next attempt.",
                    "attempt": state.attempt_count,
                },
            )
            try:
                await asyncio.to_thread(
                    recycle_job_sandbox_after_failed_evaluator_attempt,
                    state.request_id,
                )
            except Exception as exc:
                await record_event(
                    state.request_id,
                    "workflow",
                    "thinking",
                    data={
                        "message": "Job sandbox recycle failed (non-fatal); continuing retry.",
                        "error": str(exc),
                        "attempt": state.attempt_count,
                    },
                )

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
