from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.events import record_event
from app.graph.workflow import build_initial_state, run_workflow
from app.services.docker_executor import remove_job_sandbox_containers
from app.services.pr_reporter import report_workflow_result
from app.store import job_store


@dataclass(slots=True)
class WebhookJob:
    request_id: str
    event_name: str
    payload: dict[str, Any]
    received_at: datetime
    installation_id: int | None = None


class InMemoryJobQueue:
    """Simple in-process async queue with one background worker for POC."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger
        self._queue: asyncio.Queue[WebhookJob] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._worker_task and not self._worker_task.done():
            return
        self._worker_task = asyncio.create_task(self._worker_loop(), name="codesense-worker")

    async def stop(self) -> None:
        if not self._worker_task:
            return

        self._worker_task.cancel()
        try:
            await self._worker_task
        except asyncio.CancelledError:
            pass
        finally:
            self._worker_task = None

    async def enqueue(self, job: WebhookJob) -> None:
        await self._queue.put(job)

    async def _worker_loop(self) -> None:
        while True:
            job = await self._queue.get()
            start = time.perf_counter()

            self._logger.info(
                "Job started",
                extra={
                    "request_id": job.request_id,
                    "stage": "job_started",
                    "status": "running",
                },
            )

            try:
                await record_event(
                    job.request_id,
                    "workflow",
                    "job_started",
                    data={},
                )
                job_store.update(
                    job.request_id,
                    status="running",
                    current_stage="starting",
                )

                initial_state = build_initial_state(
                    request_id=job.request_id,
                    event_name=job.event_name,
                    payload=job.payload,
                    installation_id=job.installation_id,
                )
                result = await run_workflow(initial_state)

                await record_event(
                    job.request_id,
                    "reporter",
                    "stage_start",
                    data={"message": "Reporting to GitHub (draft PR + PR comment)…"},
                )
                report = await report_workflow_result(result.state)

                # Remove labeled sandbox containers only after GitHub draft PR + PR comment
                # flow has finished; avoid tearing down while the workflow/sandbox is still running.
                try:
                    await asyncio.to_thread(
                        remove_job_sandbox_containers, job.request_id
                    )
                except Exception as cleanup_exc:  # pragma: no cover
                    self._logger.warning(
                        "Sandbox Docker cleanup failed",
                        extra={
                            "request_id": job.request_id,
                            "error": str(cleanup_exc),
                        },
                    )

                duration_ms = round((time.perf_counter() - start) * 1000, 2)

                job_store.update(
                    job.request_id,
                    status="completed",
                    current_stage="done",
                    final_status=result.state.final_status,
                    state=result.state.model_copy(deep=True),
                    draft_pr_url=report.draft_pr_url,
                    comment_url=report.comment_html_url,
                    workflow_success=result.success,
                    pr_comment_posted=report.comment_posted,
                )

                await record_event(
                    job.request_id,
                    "workflow",
                    "job_complete",
                    data={
                        "success": result.success,
                        "final_status": result.state.final_status,
                        "duration_ms": duration_ms,
                        "draft_pr_url": report.draft_pr_url,
                        "comment_url": report.comment_html_url,
                        "pr_comment_posted": report.comment_posted,
                    },
                )

                self._logger.info(
                    "Job finished",
                    extra={
                        "request_id": job.request_id,
                        "bug_id": result.state.bug_id,
                        "stage": "job_finished",
                        "status": "success" if result.success else "failed",
                        "duration_ms": duration_ms,
                        "data": {
                            "pr_comment_posted": report.comment_posted,
                            "final_status": result.state.final_status,
                            "stage_timings": result.state.stage_timings,
                        },
                    },
                )
            except Exception as exc:  # pragma: no cover - defensive logging
                duration_ms = round((time.perf_counter() - start) * 1000, 2)
                job_store.update(
                    job.request_id,
                    status="failed",
                    current_stage="done",
                    error_message=str(exc),
                )
                await record_event(
                    job.request_id,
                    "workflow",
                    "job_failed",
                    data={"error": str(exc), "duration_ms": duration_ms},
                )
                self._logger.exception(
                    "Job failed",
                    extra={
                        "request_id": job.request_id,
                        "stage": "job_finished",
                        "status": "failed",
                        "duration_ms": duration_ms,
                        "error": str(exc),
                    },
                )
            finally:
                self._queue.task_done()

    def size(self) -> int:
        return self._queue.qsize()
