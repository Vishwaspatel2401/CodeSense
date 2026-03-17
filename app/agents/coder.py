from __future__ import annotations

import logging

from app.config import file_config
from app.graph.state import GitPatch, WorkflowState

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

    # Reset stale terminal state before producing a new candidate patch attempt.
    if state.final_status == "FAIL":
        state.final_status = "PENDING"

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

    patch_content = _build_deterministic_patch(primary_file=primary_file)
    state.git_patch = GitPatch(
        target_branch=f"codesense/pr-{state.pr_number}/{state.request_id[:8]}",
        patch_content=patch_content,
        test_command_to_run="auto",  # stack_detector resolves the actual command at runtime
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
