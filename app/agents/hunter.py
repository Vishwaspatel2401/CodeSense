from __future__ import annotations

from app.config import settings
from app.graph.state import ContextFile, PrimaryFile, TargetDossier, WorkflowState
from app.integrations.github_api import fetch_pr_changed_files


async def run_hunter(state: WorkflowState) -> WorkflowState:
    token = settings.github_token.get_secret_value() if settings.github_token else None
    changed_files = await fetch_pr_changed_files(
        repo_full_name=state.repo_full_name,
        pr_number=state.pr_number,
        token=token,
    )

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
    return state
