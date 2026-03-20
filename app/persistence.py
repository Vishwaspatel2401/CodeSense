from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.graph.state import WorkflowState
from app.store import JobRecord, StreamEvent

logger = logging.getLogger("codesense.persistence")

STORE_VERSION = 1


def _serialize_stream_event(ev: StreamEvent) -> dict[str, Any]:
    return {
        "job_id": ev.job_id,
        "stage": ev.stage,
        "event_type": ev.event_type,
        "data": ev.data,
        "timestamp": ev.timestamp.isoformat(),
    }


def _deserialize_stream_event(obj: dict[str, Any]) -> StreamEvent:
    ts = obj["timestamp"]
    if isinstance(ts, str):
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
    else:
        dt = datetime.now(UTC)
    return StreamEvent(
        job_id=str(obj["job_id"]),
        stage=str(obj["stage"]),
        event_type=str(obj["event_type"]),
        data=dict(obj.get("data") or {}),
        timestamp=dt,
    )


def _serialize_job_record(rec: JobRecord) -> dict[str, Any]:
    return {
        "request_id": rec.request_id,
        "repo_full_name": rec.repo_full_name,
        "pr_number": rec.pr_number,
        "status": rec.status,
        "current_stage": rec.current_stage,
        "created_at": rec.created_at.isoformat(),
        "updated_at": rec.updated_at.isoformat(),
        "final_status": rec.final_status,
        "installation_id": rec.installation_id,
        "state": rec.state.model_dump(mode="json") if rec.state else None,
        "events": [_serialize_stream_event(e) for e in rec.events],
        "draft_pr_url": rec.draft_pr_url,
        "comment_url": rec.comment_url,
        "error_message": rec.error_message,
        "workflow_success": rec.workflow_success,
        "pr_comment_posted": rec.pr_comment_posted,
    }


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    return datetime.now(UTC)


def _deserialize_job_record(obj: dict[str, Any]) -> JobRecord:
    state_raw = obj.get("state")
    state: WorkflowState | None = None
    if state_raw is not None and isinstance(state_raw, dict):
        try:
            state = WorkflowState.model_validate(state_raw)
        except Exception as exc:  # pragma: no cover
            logger.warning(
                "Skipping invalid workflow state for job %s: %s",
                obj.get("request_id"),
                exc,
            )

    events_raw = obj.get("events") or []
    events: list[StreamEvent] = []
    if isinstance(events_raw, list):
        for item in events_raw:
            if isinstance(item, dict):
                try:
                    events.append(_deserialize_stream_event(item))
                except Exception as exc:  # pragma: no cover
                    logger.warning("Skipping bad stream event: %s", exc)

    return JobRecord(
        request_id=str(obj["request_id"]),
        repo_full_name=str(obj.get("repo_full_name", "unknown/unknown")),
        pr_number=int(obj.get("pr_number", 0) or 0),
        status=str(obj.get("status", "unknown")),
        current_stage=str(obj.get("current_stage", "")),
        created_at=_parse_dt(obj.get("created_at")),
        updated_at=_parse_dt(obj.get("updated_at")),
        final_status=str(obj.get("final_status", "PENDING")),
        installation_id=(
            int(obj["installation_id"])
            if obj.get("installation_id") is not None
            else None
        ),
        state=state,
        events=events,
        draft_pr_url=obj.get("draft_pr_url"),
        comment_url=obj.get("comment_url"),
        error_message=obj.get("error_message"),
        workflow_success=obj.get("workflow_success"),
        pr_comment_posted=obj.get("pr_comment_posted"),
    )


def snapshot_document(jobs: dict[str, JobRecord]) -> dict[str, Any]:
    return {
        "version": STORE_VERSION,
        "updated_at": datetime.now(UTC).isoformat(),
        "jobs": {rid: _serialize_job_record(rec) for rid, rec in jobs.items()},
    }


def parse_document(data: dict[str, Any]) -> dict[str, JobRecord]:
    ver = data.get("version", 0)
    if ver != STORE_VERSION:
        logger.warning(
            "Storage version %s != %s; attempting best-effort load",
            ver,
            STORE_VERSION,
        )
    raw_jobs = data.get("jobs") or {}
    if not isinstance(raw_jobs, dict):
        return {}
    out: dict[str, JobRecord] = {}
    for rid, job_obj in raw_jobs.items():
        if not isinstance(job_obj, dict):
            continue
        try:
            out[str(rid)] = _deserialize_job_record(job_obj)
        except Exception as exc:  # pragma: no cover
            logger.warning("Skipping bad job record %s: %s", rid, exc)
    return out


def atomic_write_json(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps(doc, indent=2, ensure_ascii=False)
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


def load_job_store() -> int:
    """Load `assets/storage.json` into the global `job_store`. Returns job count."""
    from app.config import settings
    from app.store import job_store

    p = Path(settings.job_storage_path)
    if not p.exists():
        logger.info("No job storage file at %s — starting empty", p)
        return 0
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            logger.warning("Job storage root is not an object; ignoring")
            return 0
        jobs = parse_document(data)
        job_store.hydrate(jobs)
        logger.info("Restored %s jobs from %s", len(jobs), p)
        return len(jobs)
    except json.JSONDecodeError as exc:
        logger.exception("Corrupt job storage JSON: %s", exc)
        return 0
    except Exception as exc:  # pragma: no cover
        logger.exception("Failed to load job store: %s", exc)
        return 0


def save_job_store() -> None:
    """Write current jobs to disk (atomic)."""
    from app.config import settings
    from app.store import job_store

    p = Path(settings.job_storage_path)
    with job_store._lock:
        snapshot = dict(job_store._jobs)
    doc = snapshot_document(snapshot)
    atomic_write_json(p, doc)
