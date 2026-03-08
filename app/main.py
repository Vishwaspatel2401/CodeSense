from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
import logging
from uuid import uuid4

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from app.config import file_config, settings
from app.logging import configure_logging
from app.queue import InMemoryJobQueue, WebhookJob
from app.services.webhook_parser import should_trigger_codesense

configure_logging(settings.log_level)
logger = logging.getLogger("codesense.webhook")


@asynccontextmanager
async def lifespan(app: FastAPI):
    job_queue = InMemoryJobQueue(logger=logger)
    await job_queue.start()
    app.state.job_queue = job_queue
    logger.info(
        "Worker started",
        extra={
            "stage": "worker_started",
            "status": "ready",
        },
    )

    try:
        yield
    finally:
        await app.state.job_queue.stop()
        logger.info(
            "Worker stopped",
            extra={
                "stage": "worker_stopped",
                "status": "stopped",
            },
        )


app = FastAPI(title="CodeSense", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "codesense"}


@app.post("/webhook/github")
async def github_webhook(
    request: Request,
    x_github_event: str | None = Header(default=None),
) -> JSONResponse:
    try:
        payload = await request.json()
    except ValueError:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "message": "Invalid JSON payload",
            },
        )

    request_id = str(uuid4())

    logger.info(
        "Webhook received",
        extra={
            "request_id": request_id,
            "stage": "webhook_received",
            "status": "accepted",
        },
    )

    if x_github_event != "issue_comment":
        return JSONResponse(
            status_code=200,
            content={
                "request_id": request_id,
                "ok": False,
                "message": "Ignored: only issue_comment events are supported in POC",
            },
        )

    if not should_trigger_codesense(payload):
        return JSONResponse(
            status_code=200,
            content={
                "request_id": request_id,
                "ok": False,
                "message": "Ignored: not a PR comment with @CodeSense",
            },
        )

    job = WebhookJob(
        request_id=request_id,
        event_name=x_github_event,
        payload=payload,
        received_at=datetime.now(UTC),
    )
    await request.app.state.job_queue.enqueue(job)

    queue_size = request.app.state.job_queue.size()

    logger.info(
        "Job enqueued",
        extra={
            "request_id": request_id,
            "stage": "job_enqueued",
            "status": "queued",
        },
    )

    return JSONResponse(
        status_code=202,
        content={
            "request_id": request_id,
            "ok": True,
            "message": "CodeSense job queued.",
            "trusted_mode": settings.trusted_mode,
            "configured_test_command": file_config.testing.command,
            "queue_size": queue_size,
        },
    )
