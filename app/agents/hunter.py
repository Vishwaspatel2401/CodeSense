from __future__ import annotations

import json
import logging

from pydantic import ValidationError

from app.agent_io_log import log_agent_io
from app.config import settings
from app.events import record_event

from app.graph.state import ContextFile, PrimaryFile, TargetDossier, WorkflowState
from app.integrations.github_api import (
    fetch_pr_changed_files,
    fetch_pr_head_file_bundle_for_paths,
    resolve_token,
)
from app.integrations.llm_client import LLMClientError, OpenRouterClient

logger = logging.getLogger("codesense.hunter")


def _bundle_paths_for_dossier(
    changed_files: list[str], dossier: TargetDossier
) -> list[str]:
    """Primary first (largest share of byte budget), then PR order, then extra context paths."""
    seen: set[str] = set()
    ordered: list[str] = []

    def add(path: str) -> None:
        if path and path not in seen:
            seen.add(path)
            ordered.append(path)

    add(dossier.primary_file.filepath)
    for p in changed_files:
        add(p)
    for c in dossier.context_files:
        add(c.filepath)
    return ordered


async def run_hunter(state: WorkflowState) -> WorkflowState:
    token = await resolve_token(state.installation_id)

    await record_event(
        state.request_id,
        "hunter",
        "thinking",
        data={"message": "Resolving GitHub token and fetching PR changed files."},
    )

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
    log_agent_io(
        agent="hunter",
        direction="input",
        request_id=state.request_id,
        bug_id=state.bug_id,
        payload={
            "repo_full_name": state.repo_full_name,
            "pr_number": state.pr_number,
            "event_name": state.event_name,
            "token_configured": bool(token),
            "attempt_count": state.attempt_count,
        },
    )

    fetch_result = await fetch_pr_changed_files(
        repo_full_name=state.repo_full_name,
        pr_number=state.pr_number,
        token=token,
    )
    changed_files = fetch_result.files

    await record_event(
        state.request_id,
        "hunter",
        "thinking",
        data={
            "message": f"GitHub returned {len(changed_files)} changed file(s) for this PR.",
        },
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
        log_agent_io(
            agent="hunter",
            direction="output",
            request_id=state.request_id,
            bug_id=state.bug_id,
            payload={
                "status": "completed",
                "changed_files": [],
                "primary_file": state.target_dossier.primary_file.filepath,
                "context_files": [],
                "risk_level": state.target_dossier.risk_level,
                "hunter_analysis": state.target_dossier.hunter_analysis,
                "github_api_error_type": fetch_result.error_type,
                "github_api_error_message": fetch_result.error_message,
            },
        )
        await record_event(
            state.request_id,
            "hunter",
            "output",
            data={
                "message": "Target dossier (no changed files from GitHub).",
                "dossier": state.target_dossier.model_dump(mode="json"),
            },
        )
        state.pr_diff = None
        state.pr_head_sha = None
        state.pr_head_file_bundle = None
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

    excerpt = fetch_result.unified_diff_excerpt.strip()
    path_list = "\n".join(changed_files)
    state.pr_diff = excerpt if excerpt else path_list

    llm: OpenRouterClient | None = None
    if settings.openrouter_api_key:
        llm = OpenRouterClient(
            model_name=settings.model_name,
            api_key=settings.openrouter_api_key.get_secret_value(),
        )
    if llm is not None:
        await record_event(
            state.request_id,
            "hunter",
            "thinking",
            data={"message": "Calling LLM to refine primary file, context, and risk."},
        )
        diff_for_prompt = state.pr_diff or ""
        if len(diff_for_prompt) > settings.max_prompt_pr_diff:
            diff_for_prompt = diff_for_prompt[: settings.max_prompt_pr_diff - 20] + "\n...<truncated>"
        diff_label = (
            "GitHub per-file unified diff excerpts (base→head)"
            if excerpt
            else "Changed paths (GitHub did not return per-file patches)"
        )
        try:
            raw = await llm.complete_text(
                request_id=state.request_id,
                bug_id=state.bug_id,
                system_prompt=(
                    "Reply with one JSON object only (no markdown). Keys: primary_file "
                    "{filepath, suspected_lines}, context_files [{filepath, relevance_summary}], "
                    "risk_level (1-10), hunter_analysis."
                ),
                user_prompt=(
                    f"bug_id: {state.bug_id}\nrepo: {state.repo_full_name}\n"
                    f"pr_number: {state.pr_number}\nchanged_files: {json.dumps(changed_files)}\n\n"
                    f"{diff_label}:\n{diff_for_prompt}"
                ),
                timeout_seconds=60,
                max_tokens=2048,
                temperature=0.1,
            )
            cap = settings.stream_log_max_chars
            await record_event(
                state.request_id,
                "hunter",
                "thinking",
                data={
                    "message": "OpenRouter raw reply (before JSON parse)",
                    "raw_openrouter_reply": raw[:cap],
                },
            )
            start, end = raw.find("{"), raw.rfind("}")
            if start == -1 or end <= start:
                raise ValueError("no json")
            data = json.loads(raw[start : end + 1])
            data["bug_id"] = state.bug_id
            state.target_dossier = TargetDossier.model_validate(data)
            await record_event(
                state.request_id,
                "hunter",
                "thinking",
                data={
                    "message": "LLM dossier applied.",
                    "primary_file": state.target_dossier.primary_file.filepath,
                    "risk_level": state.target_dossier.risk_level,
                },
            )
        except (LLMClientError, ValueError, json.JSONDecodeError, ValidationError):
            logger.warning(
                "Hunter LLM dossier skipped; keeping heuristic dossier",
                extra={
                    "request_id": state.request_id,
                    "bug_id": state.bug_id,
                    "stage": "hunter_llm",
                },
            )
    else:
        await record_event(
            state.request_id,
            "hunter",
            "thinking",
            data={"message": "Using heuristic dossier (no LLM or LLM disabled)."},
        )

    state.pr_head_sha = None
    state.pr_head_file_bundle = None
    if token:
        bundle_paths = _bundle_paths_for_dossier(changed_files, state.target_dossier)
        head_sha, bundle = await fetch_pr_head_file_bundle_for_paths(
            repo_full_name=state.repo_full_name,
            pr_number=state.pr_number,
            paths=bundle_paths,
            token=token,
            max_total=min(settings.max_prompt_pr_diff, 240_000),
        )
        state.pr_head_sha = head_sha
        if bundle.strip():
            state.pr_head_file_bundle = bundle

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
                "pr_diff_len": len(state.pr_diff or ""),
            },
        },
    )
    log_agent_io(
        agent="hunter",
        direction="output",
        request_id=state.request_id,
        bug_id=state.bug_id,
        payload={
            "status": "completed",
            "changed_files": changed_files,
            "primary_file": state.target_dossier.primary_file.filepath,
            "context_files": [c.filepath for c in state.target_dossier.context_files],
            "risk_level": state.target_dossier.risk_level,
            "hunter_analysis": state.target_dossier.hunter_analysis,
            "pr_head_sha": state.pr_head_sha,
            "pr_diff_excerpt": (state.pr_diff or "")[:4000],
            "github_api_error_type": fetch_result.error_type,
            "github_api_error_message": fetch_result.error_message,
        },
    )
    await record_event(
        state.request_id,
        "hunter",
        "output",
        data={
            "message": "Target dossier (final).",
            "dossier": state.target_dossier.model_dump(mode="json"),
        },
    )
    return state
