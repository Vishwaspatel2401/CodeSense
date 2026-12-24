from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PrimaryFile(BaseModel):
    filepath: str
    suspected_lines: list[int] = Field(default_factory=list)


class ContextFile(BaseModel):
    filepath: str
    relevance_summary: str


class TargetDossier(BaseModel):
    bug_id: str
    primary_file: PrimaryFile
    context_files: list[ContextFile] = Field(default_factory=list)
    risk_level: int = Field(ge=1, le=10)
    hunter_analysis: str


class GitPatch(BaseModel):
    target_branch: str
    patch_content: str
    test_command_to_run: str
    # Marker patch used when no LLM is configured; it fixes nothing, so never propose it.
    is_placeholder: bool = False


class ChangedFile(BaseModel):
    """One file as it was right after the patch was applied."""

    path: str
    mode: str
    content_b64: str | None = None  # None means the patch deleted the file


class TestedChange(BaseModel):
    """The exact commit and file contents the evaluator tested."""

    __test__ = False  # not a pytest class

    head_sha: str
    head_ref: str | None = None
    head_repo_full_name: str | None = None
    files: list[ChangedFile] = Field(default_factory=list)


class EvaluatorLogs(BaseModel):
    status: Literal["FAIL"]
    exit_code: int
    stack_trace: str
    evaluator_feedback: str
    llm_summary_for_coder: str | None = None
    evaluator_instructions_for_coder: str | None = None


class WorkflowState(BaseModel):
    request_id: str
    bug_id: str
    pr_number: int
    repo_full_name: str
    event_name: str
    attempt_count: int = 0
    max_attempts: int = 2
    current_stage: str = "queued"
    final_status: Literal["PENDING", "PASS", "FAIL", "UNVERIFIED"] = "PENDING"
    # UNVERIFIED: nothing broke, but no test proves the fix. The reason is for people to read.
    verdict_reason: str | None = None
    fixed_tests: list[str] = Field(default_factory=list)
    stage_timings: dict[str, float] = Field(default_factory=dict)

    installation_id: int | None = None

    target_dossier: TargetDossier | None = None
    pr_diff: str | None = None
    # PR head SHA and raw file texts at that commit (for accurate git apply baselines).
    pr_head_sha: str | None = None
    pr_head_file_bundle: str | None = None
    git_patch: GitPatch | None = None
    evaluator_logs: EvaluatorLogs | None = None
    # Set on PASS and UNVERIFIED. Excluded from dumps so file contents stay out of the job store and API.
    tested_change: TestedChange | None = Field(default=None, exclude=True)


class WorkflowResult(BaseModel):
    state: WorkflowState
    success: bool
