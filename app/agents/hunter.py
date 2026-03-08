from __future__ import annotations

import logging

from app.config import settings
from app.graph.state import ContextFile, PrimaryFile, TargetDossier, WorkflowState
from app.integrations.github_api import fetch_pr_changed_files

logger = logging.getLogger("codesense.hunter")


async def run_hunter(state: WorkflowState) -> WorkflowState:
    token = settings.github_token.get_secret_value() if settings.github_token else None

    logger.info(
        "Hunter input",
        extra={
            "request_id": state.request_id,
            "bug_id": state.bug_id,
            "stage": "hunter_input",
            "status": "received",
            "data": {
                "repo_full_name": state.repo_full_name,
                "pr_number": state.pr_number,
                "event_name": state.event_name,
                "token_configured": bool(token),
            },
        },
    )

    fetch_result = await fetch_pr_changed_files(
        repo_full_name=state.repo_full_name,
        pr_number=state.pr_number,
        token=token,
    )
    changed_files = fetch_result.files

    if not changed_files:
        state.target_dossier = TargetDossier(
            bug_id=state.bug_id,
            primary_file=PrimaryFile(filepath="unknown", suspected_lines=[1, 1]),
            context_files=[],
            risk_level=3,
            hunter_analysis=(
                "No PR diff files available from GitHub API; "
                "Hunter could not build a file-targeted dossier."
            ),
        )

        logger.info(
            "Hunter output",
            extra={
                "request_id": state.request_id,
                "bug_id": state.bug_id,
                "stage": "hunter_output",
                "status": "completed",
                "data": {
                    "changed_files": [],
                    "github_api_error_type": fetch_result.error_type,
                    "github_api_error_message": fetch_result.error_message,
                    "github_api_http_status": fetch_result.http_status,
                    "primary_file": state.target_dossier.primary_file.filepath,
                    "context_file_count": len(state.target_dossier.context_files),
                    "risk_level": state.target_dossier.risk_level,
                },
            },
        )
        return state

    primary = changed_files[0]
    context = [
        ContextFile(
            filepath=path,
            relevance_summary="Changed in PR diff; included for hunter context.",
        )
        for path in changed_files[1:]
    ]

    state.target_dossier = TargetDossier(
        bug_id=state.bug_id,
        primary_file=PrimaryFile(filepath=primary, suspected_lines=[1, 1]),
        context_files=context,
        risk_level=4,
        hunter_analysis=(
            "Hunter constrained analysis to PR diff file list against main branch."
        ),
    )

    logger.info(
        "Hunter output",
        extra={
            "request_id": state.request_id,
            "bug_id": state.bug_id,
            "stage": "hunter_output",
            "status": "completed",
            "data": {
                "changed_files": changed_files,
                "github_api_error_type": fetch_result.error_type,
                "github_api_error_message": fetch_result.error_message,
                "github_api_http_status": fetch_result.http_status,
                "primary_file": state.target_dossier.primary_file.filepath,
                "context_file_count": len(state.target_dossier.context_files),
                "risk_level": state.target_dossier.risk_level,
            },
        },
    )
    return state
