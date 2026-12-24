from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from app.graph.state import TestedChange, WorkflowState
from app.integrations.github_api import (
    create_branch,
    create_commit,
    create_draft_pr,
    fetch_pr_head,
    post_pr_comment,
    resolve_token,
)

logger = logging.getLogger("codesense.pr_reporter")

_MENTION_RE = re.compile("@codesense", re.IGNORECASE)
_MAX_PATCH_IN_COMMENT = 50_000  # GitHub's comment limit is 65,536 characters
_MAX_TESTS_IN_COMMENT = 10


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


def _plain(text: str) -> str:
    """Text for inside backticks. Test names come from the PR, so they must not add markdown."""
    return re.sub(r"[`\s]+", " ", text)[:1000]


def _build_report_body(
    state: WorkflowState,
    *,
    source_branch: str,
    codesense_branch: str | None,
    draft_pr_created: bool,
    draft_pr_url: str | None,
    include_pr_automation: bool,
    no_pr_reason: str | None = None,
) -> str:
    dossier = state.target_dossier
    patch = state.git_patch
    evaluator_logs = state.evaluator_logs

    primary_file = dossier.primary_file.filepath if dossier else "unknown"
    context_paths = [item.filepath for item in dossier.context_files] if dossier else []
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
            f"- CodeSense branch: `{codesense_branch or 'none'}`",
            f"- Test command: `{test_command}`",
        ]
    )

    if state.fixed_tests:
        shown = [f"- `{_plain(name)}`" for name in state.fixed_tests[:_MAX_TESTS_IN_COMMENT]]
        hidden = len(state.fixed_tests) - len(shown)
        lines.extend(["", "### Tests that failed before the patch and pass now", *shown])
        if hidden:
            lines.append(f"- and {hidden} more")
    if state.verdict_reason:
        lines.extend(["", "### Not verified", f"`{_plain(state.verdict_reason)}`"])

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
        if no_pr_reason:
            lines.append(f"- Why there is no draft PR: {no_pr_reason}")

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


def _reason_not_to_open_pr(state: WorkflowState) -> str | None:
    """Why this run must not open a draft PR, or None when it may."""
    patch, tested = state.git_patch, state.tested_change
    if state.final_status not in ("PASS", "UNVERIFIED"):
        return "the fix did not pass evaluation"
    if patch is not None and patch.is_placeholder:
        return "this is a placeholder patch (no LLM is configured), not a real fix"
    if state.final_status == "UNVERIFIED":
        return "the fix is not proven, so please check the patch yourself"
    if patch is None:
        return "there is no patch"
    if tested is None:
        return "the tested files could not be recorded"
    if not tested.files:
        return "the patch does not change any files"
    if (tested.head_repo_full_name or "").lower() != state.repo_full_name.lower():
        return "the original PR comes from a fork, so its branch is not in this repository"
    if not tested.head_ref:
        return "the original PR branch is unknown"
    return None


def _patch_section(patch_content: str) -> str:
    """The patch as a code block, for runs that passed or could not be verified but have no PR."""
    if _MENTION_RE.search(patch_content) or len(patch_content) > _MAX_PATCH_IN_COMMENT:
        return "\n\n### Patch\nToo long or not safe to show here; see the CodeSense dashboard."
    longest = max((len(run) for run in re.findall(r"`+", patch_content)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"\n\n### Patch\n{fence}diff\n{patch_content}{fence}"


async def _create_fix_branch(
    state: WorkflowState, tested: TestedChange, token: str | None
) -> tuple[str | None, str | None]:
    """Commit the tested files, then point a new branch at them: ``(branch, error)``."""
    commit = await create_commit(
        repo_full_name=state.repo_full_name,
        parent_sha=tested.head_sha,
        files=tested.files,
        message=f"CodeSense: proposed fix for PR #{state.pr_number}",
        token=token,
    )
    if not commit.created or not commit.commit_sha:
        return None, commit.error_message or "the commit could not be created"

    # Include request_id so each run gets a unique ref (avoids 422 from stale branch names).
    short_id = re.sub(r"[^A-Za-z0-9]", "", state.request_id)[:8] or "run"
    base_name = (
        f"codesense/pr-{state.pr_number}/{short_id}-"
        f"{_sanitize_branch_component(tested.head_ref or '')}"
    )
    branch = await create_branch(
        repo_full_name=state.repo_full_name,
        branch_name=base_name,
        sha=commit.commit_sha,
        token=token,
    )
    # Rare collision: wait for GitHub consistency, then try suffixed names.
    for idx in range(2, 5):
        if branch.created or branch.error_type != "branch_exists_or_invalid_ref":
            break
        await asyncio.sleep(0.75 * idx)
        branch = await create_branch(
            repo_full_name=state.repo_full_name,
            branch_name=f"{base_name}-{idx}",
            sha=commit.commit_sha,
            token=token,
        )
    if not branch.created:
        return None, branch.error_message or "the branch could not be created"
    return branch.branch_name, None


async def report_workflow_result(state: WorkflowState) -> ReportResult:
    token = await resolve_token(state.installation_id)
    tested = state.tested_change

    source_branch = tested.head_ref if tested else None
    if not source_branch:
        pr_head = await fetch_pr_head(
            repo_full_name=state.repo_full_name,
            pr_number=state.pr_number,
            token=token,
        )
        source_branch = pr_head.head_ref or "unknown"

    codesense_branch: str | None = None
    draft_pr_url: str | None = None
    draft_pr_created = False
    no_pr_reason = _reason_not_to_open_pr(state)

    if no_pr_reason is None and tested is not None:
        codesense_branch, no_pr_reason = await _create_fix_branch(state, tested, token)

    if codesense_branch:
        if state.git_patch:
            state.git_patch.target_branch = codesense_branch
        draft_result = await create_draft_pr(
            repo_full_name=state.repo_full_name,
            title=f"[CodeSense] Draft fix proposal for PR #{state.pr_number}",
            body=_build_report_body(
                state,
                source_branch=source_branch,
                codesense_branch=codesense_branch,
                draft_pr_created=False,
                draft_pr_url=None,
                include_pr_automation=False,
            ),
            head_branch=codesense_branch,
            # Target the original PR's branch, so the draft shows only the fix.
            base_branch=source_branch,
            token=token,
        )
        draft_pr_created = draft_result.created or draft_result.already_exists
        draft_pr_url = draft_result.html_url
        if not draft_pr_created:
            no_pr_reason = draft_result.error_message or "GitHub refused the draft PR"
        logger.log(
            logging.INFO if draft_pr_created else logging.WARNING,
            "Draft PR ready" if draft_pr_created else "Draft PR creation failed",
            extra={
                "request_id": state.request_id,
                "bug_id": state.bug_id,
                "stage": "pr_draft_created",
                "status": "success" if draft_pr_created else "failed",
                "data": {
                    "repo_full_name": state.repo_full_name,
                    "source_pr_number": state.pr_number,
                    "draft_pr_number": draft_result.number,
                    "draft_pr_url": draft_pr_url,
                    "already_exists": draft_result.already_exists,
                    "head_branch": codesense_branch,
                    "base_branch": source_branch,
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
        no_pr_reason=no_pr_reason,
    )
    # A comment that mentions the bot would start another job.
    body = _MENTION_RE.sub("CodeSense", body)
    patch = state.git_patch
    if (
        state.final_status in ("PASS", "UNVERIFIED")
        and not draft_pr_created
        and patch is not None
        and not patch.is_placeholder
    ):
        body += _patch_section(patch.patch_content)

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
