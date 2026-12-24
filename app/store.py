from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.graph.state import WorkflowState


@dataclass
class StreamEvent:
    """A single timeline event for a job (SSE + REST history)."""

    job_id: str
    stage: str
    event_type: str
    data: dict[str, Any]
    timestamp: datetime

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "stage": self.stage,
            "event_type": self.event_type,
            "data": self.data,
            "timestamp": self.timestamp.isoformat(),
        }


@dataclass
class JobRecord:
    request_id: str
    repo_full_name: str
    pr_number: int
    status: str  # queued, running, completed, failed
    current_stage: str
    created_at: datetime
    updated_at: datetime
    final_status: str  # PENDING, PASS, FAIL, UNVERIFIED
    installation_id: int | None = None
    state: WorkflowState | None = None
    events: list[StreamEvent] = field(default_factory=list)
    draft_pr_url: str | None = None
    comment_url: str | None = None
    error_message: str | None = None
    workflow_success: bool | None = None
    pr_comment_posted: bool | None = None

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "repo_full_name": self.repo_full_name,
            "pr_number": self.pr_number,
            "status": self.status,
            "current_stage": self.current_stage,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "final_status": self.final_status,
            "draft_pr_url": self.draft_pr_url,
            "comment_url": self.comment_url,
            "workflow_success": self.workflow_success,
            "pr_comment_posted": self.pr_comment_posted,
        }


class JobStore:
    """Thread-safe job storage; persisted to JSON when persistence is enabled."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}

    def _persist(self) -> None:
        from app.persistence import save_job_store

        save_job_store()

    def hydrate(self, jobs: dict[str, JobRecord]) -> None:
        """Replace all jobs (used at startup from disk)."""
        with self._lock:
            self._jobs.clear()
            self._jobs.update(jobs)

    def create(self, record: JobRecord) -> None:
        with self._lock:
            self._jobs[record.request_id] = record
        self._persist()

    def get(self, request_id: str) -> JobRecord | None:
        with self._lock:
            return self._jobs.get(request_id)

    def update(self, request_id: str, **kwargs: Any) -> None:
        with self._lock:
            rec = self._jobs.get(request_id)
            if not rec:
                return
            for key, value in kwargs.items():
                if hasattr(rec, key):
                    setattr(rec, key, value)
            rec.updated_at = datetime.now(UTC)
        self._persist()

    def list_all(self) -> list[JobRecord]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda r: r.created_at, reverse=True)

    def list_by_repo(self, repo_full_name: str) -> list[JobRecord]:
        with self._lock:
            out = [r for r in self._jobs.values() if r.repo_full_name == repo_full_name]
            return sorted(out, key=lambda r: r.created_at, reverse=True)

    def repos_with_jobs(self) -> list[str]:
        with self._lock:
            return sorted({r.repo_full_name for r in self._jobs.values()})

    def append_event(self, request_id: str, ev: StreamEvent) -> None:
        with self._lock:
            rec = self._jobs.get(request_id)
            if rec:
                rec.events.append(ev)
                rec.updated_at = datetime.now(UTC)
        self._persist()


job_store = JobStore()


def extract_repo_pr_from_payload(payload: dict[str, Any]) -> tuple[int, str]:
    """Match build_initial_state rules for PR number and repo full name."""
    raw_issue = payload.get("issue")
    raw_repository = payload.get("repository")
    issue: dict[str, Any] = raw_issue if isinstance(raw_issue, dict) else {}
    repository: dict[str, Any] = raw_repository if isinstance(raw_repository, dict) else {}
    pr_number = int(issue.get("number", 0) or 0)
    repo_full_name = str(repository.get("full_name", "unknown/unknown"))
    return pr_number, repo_full_name
