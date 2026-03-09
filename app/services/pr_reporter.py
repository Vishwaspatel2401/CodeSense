from __future__ import annotations

import logging

from app.config import settings
from app.graph.state import WorkflowState
from app.integrations.github_api import post_pr_comment

logger = logging.getLogger("codesense.pr_reporter")


def _build_report_body(state: WorkflowState) -> str:
    dossier = state.target_dossier
    patch = state.git_patch
    evaluator_logs = state.evaluator_logs

    primary_file = dossier.primary_file.filepath if dossier else "unknown"
    context_count = len(dossier.context_files) if dossier else 0
    branch = patch.target_branch if patch else "n/a"
    test_command = patch.test_command_to_run if patch else "n/a"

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
        f"- Context files: `{context_count}`",
        "",
        "### Coder",
        f"- Target branch: `{branch}`",
        f"- Test command: `{test_command}`",
        "",
    ]

    if evaluator_logs:
        lines.extend(
            [
                "### Evaluator Failure Details",
                f"- Exit code: `{evaluator_logs.exit_code}`",
                f"- Feedback: {evaluator_logs.evaluator_feedback}",
                "",
            ]
        )

    return "\n".join(lines)


async def report_workflow_result(state: WorkflowState) -> bool:
    token = settings.github_token.get_secret_value() if settings.github_token else None
    body = _build_report_body(state)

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
                },
            },
        )
        return True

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
    return False
