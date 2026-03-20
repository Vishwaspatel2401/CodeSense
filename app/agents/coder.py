from __future__ import annotations

import json
import logging

from app.config import file_config, settings
from app.events import record_event
from app.graph.state import GitPatch, WorkflowState
from app.integrations.llm_client import LLMClientError, OpenRouterClient

logger = logging.getLogger("codesense.coder")


def _build_deterministic_patch(primary_file: str) -> str:
    target_file = "codesense_poc_marker.txt"
    marker = (
        f"CodeSense POC marker for {primary_file}"
        if primary_file and primary_file != "unknown"
        else "CodeSense POC marker"
    )
    return (
        f"diff --git a/{target_file} b/{target_file}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/{target_file}\n"
        "@@ -0,0 +1 @@\n"
        f"+{marker}\n"
    )


async def run_coder(state: WorkflowState) -> WorkflowState:
    dossier = state.target_dossier
    configured_test_command = file_config.testing.command

    if dossier is None:
        await record_event(
            state.request_id,
            "coder",
            "error",
            data={"message": "Missing target dossier; cannot generate a patch."},
        )
        logger.error(
            "Coder fail-fast: missing target dossier",
            extra={
                "request_id": state.request_id,
                "bug_id": state.bug_id,
                "stage": "coder_input",
                "status": "failed",
                "error": "Missing target_dossier",
                "data": {
                    "attempt_count": state.attempt_count,
                    "configured_test_command": configured_test_command,
                },
            },
        )
        state.final_status = "FAIL"
        state.git_patch = None
        return state

    primary_file = dossier.primary_file.filepath

    if state.final_status == "FAIL":
        state.final_status = "PENDING"

    await record_event(
        state.request_id,
        "coder",
        "thinking",
        data={
            "message": f"Building patch (attempt {state.attempt_count}); "
            f"primary file `{primary_file}`.",
            "evaluator_retry": state.attempt_count > 1,
        },
    )

    logger.info(
        "Coder input",
        extra={
            "request_id": state.request_id,
            "bug_id": state.bug_id,
            "stage": "coder_input",
            "status": "received",
            "data": {
                "attempt_count": state.attempt_count,
                "primary_file": primary_file,
                "target_dossier_present": True,
                "configured_test_command": configured_test_command,
            },
        },
    )

    llm: OpenRouterClient | None = None
    if settings.openrouter_api_key:
        llm = OpenRouterClient(
            model_name=settings.model_name,
            api_key=settings.openrouter_api_key.get_secret_value(),
        )
    patch_content: str | None = None

    if llm is not None:
        await record_event(
            state.request_id,
            "coder",
            "thinking",
            data={"message": "Calling LLM to produce a unified diff."},
        )
        raw_diff = state.pr_diff or ""
        if len(raw_diff) > settings.max_prompt_pr_diff:
            raw_diff = raw_diff[: settings.max_prompt_pr_diff - 20] + "\n...<truncated>"
        retry = ""
        if state.attempt_count > 1 and state.evaluator_logs is not None:
            ev = state.evaluator_logs
            hint = ev.llm_summary_for_coder or f"{ev.evaluator_feedback}\n\n{ev.stack_trace}"
            if len(hint) > settings.max_prompt_stack:
                hint = hint[: settings.max_prompt_stack - 15] + "\n...<truncated>"
            retry = f"\n\nPrevious failure — fix this:\n{hint}\n"
        try:
            raw = await llm.complete_text(
                request_id=state.request_id,
                bug_id=state.bug_id,
                system_prompt=(
                    "Output only a valid git unified diff for the PR head, starting with "
                    "'diff --git a/... b/...'. No markdown fences or explanation."
                ),
                user_prompt=(
                    f"{json.dumps(dossier.model_dump(), indent=2)}\n\n"
                    f"PR changed paths (from GitHub file list):\n{raw_diff}\n\n"
                    f"Tests run as: {configured_test_command}{retry}"
                ),
                timeout_seconds=120,
                max_tokens=8192,
                temperature=0.1,
            )
            cap = settings.stream_log_max_chars
            await record_event(
                state.request_id,
                "coder",
                "thinking",
                data={
                    "message": "OpenRouter raw reply (unified diff, before cleanup)",
                    "raw_openrouter_reply": raw[:cap],
                },
            )
            t = raw.strip()
            if t.startswith("```"):
                lines = t.split("\n")
                lines = lines[1:] if lines else lines
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                t = "\n".join(lines).strip()
            if t.splitlines() and t.splitlines()[0].startswith("diff --git "):
                patch_content = t
        except LLMClientError:
            pass

    if patch_content is None:
        if llm is None:
            await record_event(
                state.request_id,
                "coder",
                "thinking",
                data={"message": "No LLM configured — using deterministic POC patch."},
            )
            patch_content = _build_deterministic_patch(primary_file=primary_file)
        else:
            state.final_status = "FAIL"
            state.git_patch = None
            return state

    state.git_patch = GitPatch(
        target_branch=f"codesense/pr-{state.pr_number}/{state.request_id[:8]}",
        patch_content=patch_content,
        test_command_to_run="auto",  # stack_detector resolves the actual command at runtime
    )

    await record_event(
        state.request_id,
        "coder",
        "output",
        data={
            "message": "Patch ready (full unified diff below).",
            "target_branch": state.git_patch.target_branch,
            "patch_content": patch_content,
        },
    )

    logger.info(
        "Coder output",
        extra={
            "request_id": state.request_id,
            "bug_id": state.bug_id,
            "stage": "coder_output",
            "status": "completed",
            "data": {
                "target_branch": state.git_patch.target_branch,
                "patch_header": state.git_patch.patch_content.splitlines()[:3],
                "test_command_to_run": state.git_patch.test_command_to_run,
            },
        },
    )

    return state
