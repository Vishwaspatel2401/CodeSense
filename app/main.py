from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
import json
import logging
from uuid import uuid4

from fastapi import FastAPI, Header, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from app.api.jobs import router as jobs_router
from app.config import file_config, settings
from app.events import event_bus, record_event
from app.logging import configure_logging
from app.queue import InMemoryJobQueue, WebhookJob
from app.services.webhook_parser import parse_codesense_webhook
from app.persistence import load_job_store
from app.store import JobRecord, extract_repo_pr_from_payload, job_store

configure_logging(settings.log_level, settings.log_file)
logger = logging.getLogger("codesense.webhook")


@asynccontextmanager
async def lifespan(app: FastAPI):
    restored = load_job_store()
    logger.info(
        "Job store ready",
        extra={
            "stage": "job_store_ready",
            "status": "ok",
            "data": {"restored_jobs": restored},
        },
    )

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

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(jobs_router, prefix="/api")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "codesense"}


@app.get("/events/stream")
async def event_stream(
    request_id: str | None = Query(default=None, description="Filter events to one job"),
) -> EventSourceResponse:
    async def event_generator():
        q = await event_bus.subscribe(request_id)
        try:
            while True:
                ev = await q.get()
                yield {"data": json.dumps(ev.to_json_dict())}
        finally:
            await event_bus.unsubscribe(q, request_id)

    return EventSourceResponse(event_generator())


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

    parse_result = parse_codesense_webhook(event_name=x_github_event, payload=payload)
    if not parse_result.accepted:
        return JSONResponse(
            status_code=200,
            content={
                "request_id": request_id,
                "ok": False,
                "message": parse_result.reason,
            },
        )

    pr_number, repo_full_name = extract_repo_pr_from_payload(payload)
    now = datetime.now(UTC)
    job_store.create(
        JobRecord(
            request_id=request_id,
            repo_full_name=repo_full_name,
            pr_number=pr_number,
            status="queued",
            current_stage="queued",
            created_at=now,
            updated_at=now,
            final_status="PENDING",
            installation_id=parse_result.installation_id,
        )
    )
    await record_event(
        request_id,
        "queued",
        "job_created",
        data={"repo_full_name": repo_full_name, "pr_number": pr_number},
    )

    job = WebhookJob(
        request_id=request_id,
        event_name=x_github_event or "unknown",
        payload=payload,
        received_at=now,
        installation_id=parse_result.installation_id,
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
