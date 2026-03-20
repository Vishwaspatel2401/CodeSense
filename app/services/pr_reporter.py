from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from app.graph.state import WorkflowState
from app.integrations.github_api import (
    create_branch,
    create_draft_pr,
    fetch_pr_head,
    post_pr_comment,
    resolve_token,
)

logger = logging.getLogger("codesense.pr_reporter")


@dataclass(slots=True)
class ReportResult:
    """Outcome of posting the run summary and optional draft PR."""

    comment_posted: bool
    draft_pr_url: str | None = None
    comment_html_url: str | None = None


def _sanitize_branch_component(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._/-]+", "-", value.strip())
    cleaned = cleaned.strip("-/. ")
    return cleaned or "source"


def _build_report_body(
    state: WorkflowState,
    *,
    source_branch: str,
    codesense_branch: str,
    draft_pr_created: bool,
    draft_pr_url: str | None,
    include_pr_automation: bool,
) -> str:
    dossier = state.target_dossier
    patch = state.git_patch
    evaluator_logs = state.evaluator_logs

    primary_file = dossier.primary_file.filepath if dossier else "unknown"
    context_paths = [item.filepath for item in dossier.context_files] if dossier else []
    branch = patch.target_branch if patch else codesense_branch
    test_command = patch.test_command_to_run if patch else "n/a"
    timing_items = sorted(state.stage_timings.items(), key=lambda item: item[0])

    lines = [
        "## CodeSense POC Run Summary",
        "",
        f"- Request ID: `{state.request_id}`",
        f"- Bug ID: `{state.bug_id}`",
        f"- Final Status: `{state.final_status}`",
        f"- Attempts: `{state.attempt_count}` / `{state.max_attempts}`",
        "",
        "### Hunter",
        f"- Primary file: `{primary_file}`",
        f"- Context files: `{len(context_paths)}`",
    ]

    if context_paths:
        lines.append("- Context file paths: " + ", ".join(f"`{path}`" for path in context_paths))
    else:
        lines.append("- Context file paths: none")

    lines.extend(
        [
            "",
            "### Coder",
            f"- Source PR branch: `{source_branch}`",
            f"- CodeSense branch: `{codesense_branch}`",
            f"- Target branch (patch contract): `{branch}`",
            f"- Test command: `{test_command}`",
        ]
    )

    lines.extend(["", "### Stage Timings"])
    if timing_items:
        for key, ms in timing_items:
            lines.append(f"- `{key}`: `{ms} ms`")
    else:
        lines.append("- none")

    if include_pr_automation:
        lines.extend(
            [
                "",
                "### PR Automation",
                f"- Draft PR created: `{'yes' if draft_pr_created else 'no'}`",
            ]
        )
        if draft_pr_url:
            lines.append(f"- Draft PR link: {draft_pr_url}")

    if evaluator_logs:
        lines.extend(
            [
                "",
                "### Evaluator Failure Details",
                f"- Exit code: `{evaluator_logs.exit_code}`",
                f"- Feedback: {evaluator_logs.evaluator_feedback}",
                "",
            ]
        )

    return "\n".join(lines)


async def report_workflow_result(state: WorkflowState) -> ReportResult:
    token = await resolve_token(state.installation_id)

    source_branch = "unknown"
    base_branch = "main"
    codesense_branch = state.git_patch.target_branch if state.git_patch else "n/a"
    pr_head = await fetch_pr_head(
        repo_full_name=state.repo_full_name,
        pr_number=state.pr_number,
        token=token,
    )

    if pr_head.found and pr_head.head_ref and pr_head.head_sha:
        source_branch = pr_head.head_ref
        if pr_head.base_ref:
            base_branch = pr_head.base_ref
        # Include request_id so each run gets a unique ref (avoids 422 from stale branch names).
        short_id = re.sub(r"[^A-Za-z0-9]", "", state.request_id)[:8] or "run"
        base_name = (
            f"codesense/pr-{state.pr_number}/{short_id}-"
            f"{_sanitize_branch_component(source_branch)}"
        )

        created_name = base_name
        create_result = await create_branch(
            repo_full_name=state.repo_full_name,
            branch_name=created_name,
            sha=pr_head.head_sha,
            token=token,
        )

        # Rare collision: wait for GitHub consistency, then try suffixed names.
        if not create_result.created and create_result.error_type == "branch_exists_or_invalid_ref":
            for idx in range(2, 5):
                await asyncio.sleep(0.75 * idx)
                candidate = f"{base_name}-{idx}"
                create_result = await create_branch(
                    repo_full_name=state.repo_full_name,
                    branch_name=candidate,
                    sha=pr_head.head_sha,
                    token=token,
                )
                if create_result.created:
                    created_name = candidate
                    break

        if create_result.created:
            codesense_branch = create_result.branch_name
            if state.git_patch:
                state.git_patch.target_branch = create_result.branch_name

    draft_pr_created = False
    draft_pr_url: str | None = None

    # Initial report body used as draft PR description. The final comment body below includes
    # draft-creation status and link (if available).
    draft_body = _build_report_body(
        state,
        source_branch=source_branch,
        codesense_branch=codesense_branch,
        draft_pr_created=False,
        draft_pr_url=None,
        include_pr_automation=False,
    )

    if codesense_branch not in ("n/a", "unknown"):
        draft_title = f"[CodeSense] Draft fix proposal for PR #{state.pr_number}"
        draft_result = await create_draft_pr(
            repo_full_name=state.repo_full_name,
            title=draft_title,
            body=draft_body,
            head_branch=codesense_branch,
            base_branch=base_branch,
            token=token,
        )
        if draft_result.created or draft_result.already_exists:
            draft_pr_created = True
            draft_pr_url = draft_result.html_url
            logger.info(
                "Draft PR ready",
                extra={
                    "request_id": state.request_id,
                    "bug_id": state.bug_id,
                    "stage": "pr_draft_created",
                    "status": "success",
                    "data": {
                        "repo_full_name": state.repo_full_name,
                        "source_pr_number": state.pr_number,
                        "draft_pr_number": draft_result.number,
                        "draft_pr_url": draft_result.html_url,
                        "created_now": draft_result.created,
                        "already_exists": draft_result.already_exists,
                        "head_branch": codesense_branch,
                        "base_branch": base_branch,
                    },
                },
            )
        else:
            logger.warning(
                "Draft PR creation failed",
                extra={
                    "request_id": state.request_id,
                    "bug_id": state.bug_id,
                    "stage": "pr_draft_created",
                    "status": "failed",
                    "data": {
                        "repo_full_name": state.repo_full_name,
                        "source_pr_number": state.pr_number,
                        "head_branch": codesense_branch,
                        "base_branch": base_branch,
                        "error_type": draft_result.error_type,
                        "error_message": draft_result.error_message,
                        "http_status": draft_result.http_status,
                    },
                },
            )

    body = _build_report_body(
        state,
        source_branch=source_branch,
        codesense_branch=codesense_branch,
        draft_pr_created=draft_pr_created,
        draft_pr_url=draft_pr_url,
        include_pr_automation=True,
    )

    result = await post_pr_comment(
        repo_full_name=state.repo_full_name,
        pr_number=state.pr_number,
        token=token,
        body=body,
    )

    if result.posted:
        logger.info(
            "PR report posted",
            extra={
                "request_id": state.request_id,
                "bug_id": state.bug_id,
                "stage": "pr_comment_posted",
                "status": "success",
                "data": {
                    "repo_full_name": state.repo_full_name,
                    "pr_number": state.pr_number,
                    "stage_timings": state.stage_timings,
                },
            },
        )
        return ReportResult(
            comment_posted=True,
            draft_pr_url=draft_pr_url,
            comment_html_url=result.html_url,
        )

    logger.warning(
        "PR report failed",
        extra={
            "request_id": state.request_id,
            "bug_id": state.bug_id,
            "stage": "pr_comment_posted",
            "status": "failed",
            "data": {
                "repo_full_name": state.repo_full_name,
                "pr_number": state.pr_number,
                "error_type": result.error_type,
                "error_message": result.error_message,
                "http_status": result.http_status,
            },
        },
    )
    return ReportResult(
        comment_posted=False,
        draft_pr_url=draft_pr_url,
        comment_html_url=None,
    )
