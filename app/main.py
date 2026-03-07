from __future__ import annotations

import logging
from uuid import uuid4

from fastapi import FastAPI, Header, Request

from app.config import file_config, settings
from app.logging import configure_logging
from app.services.webhook_parser import should_trigger_codesense

configure_logging(settings.log_level)
logger = logging.getLogger("codesense.webhook")

app = FastAPI(title="CodeSense", version="0.1.0")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "codesense"}


@app.post("/webhook/github")
async def github_webhook(
    request: Request,
    x_github_event: str | None = Header(default=None),
) -> dict[str, str | bool]:
    payload = await request.json()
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
        return {
            "request_id": request_id,
            "ok": False,
            "message": "Ignored: only issue_comment events are supported in POC",
        }

    if not should_trigger_codesense(payload):
        return {
            "request_id": request_id,
            "ok": False,
            "message": "Ignored: not a PR comment with @CodeSense",
        }

    logger.info(
        "POC trigger accepted",
        extra={
            "request_id": request_id,
            "stage": "job_enqueued",
            "status": "hello_world",
        },
    )

    return {
        "request_id": request_id,
        "ok": True,
        "message": "Hello from CodeSense POC. Webhook wiring works.",
        "trusted_mode": settings.trusted_mode,
        "configured_test_command": file_config.testing.command,
    }
