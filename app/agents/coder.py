from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from app.agent_io_log import log_agent_io
from app.config import file_config, settings
from app.events import record_event
from app.graph.state import GitPatch, WorkflowState
from app.integrations.llm_client import LLMClientError, OpenRouterClient

logger = logging.getLogger("codesense.coder")

_PATCH_START = "<<<CODESENSE_PATCH>>>"
_PATCH_END = "<<<END_CODESENSE_PATCH>>>"
_GIT_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@(?: .*)?$")

CODER_SYSTEM_PROMPT = (
    "You are a precise patch tool; the reply is machine-parsed.\n"
    f"Output exactly one unified diff enclosed by markers `{_PATCH_START}` and `{_PATCH_END}`.\n"
    "No markdown fences and no prose outside those markers.\n"
    "Inside the markers, first non-empty line must be `diff --git a/<path> b/<path>`.\n"
    "Per changed file include: `diff --git`, matching `---` and `+++`, then at least one hunk header.\n"
    "Every hunk header must be valid git form: `@@ -old_start,old_len +new_start,new_len @@`.\n"
    "Hunk lines must begin with exactly one of: space, '+', '-', or '\\'.\n"
    "Multi-file patches: each new file starts at column 0 with `diff --git`.\n\n"
    "The PR-head bundle shows each file with numbered lines like `  7| <content>`.  The line numbers "
    "are reference only — do NOT include the `  N| ` prefix in your diff.  Use the line numbers to "
    "set accurate `@@ -old_start,old_len +new_start,new_len @@` headers.  Remove lines (`-`) and "
    "context (leading space) must match the **content after the `| `** exactly — punctuation, "
    "trailing spaces, LFs.  The GitHub base→head excerpt is pre-PR: do **not** copy '-' or context "
    "from it; use the head bundle only.\n\n"
    "Fix the source code only. Do not add or change tests, conftest.py, or test settings "
    "(pytest.ini, pyproject.toml, setup.cfg, tox.ini, codesense.yaml): such a patch is never "
    "accepted as a fix.\n\n"
    "CodeSense applies the patch with `git apply` on a fresh clone at PR HEAD. "
    "Do not rely on server-side patch repairs."
)

CODER_USER_OUTPUT_SPEC = """\
## Output (whole assistant message = the patch)

- First line: `<<<CODESENSE_PATCH>>>`
- Last line: `<<<END_CODESENSE_PATCH>>>`
- Between markers: exactly one valid unified diff (no commentary).
- First non-empty line inside the patch body: `diff --git ...`
- Each file section must include `---`, `+++`, and at least one `@@ ... @@`.
- Use only the PR head file bundle for `-` and context lines (never from base→head excerpt).

---
"""


def _extract_patch_body(raw: str) -> str | None:
    text = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff").strip()
    if not text:
        return None
    if _PATCH_START in text and _PATCH_END in text:
        start = text.find(_PATCH_START) + len(_PATCH_START)
        end = text.find(_PATCH_END, start)
        if end > start:
            return text[start:end].strip()
    return text


def _split_sections(lines: list[str]) -> list[list[str]]:
    sections: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if line.startswith("diff --git "):
            if current:
                sections.append(current)
            current = [line]
        elif current:
            current.append(line)
    if current:
        sections.append(current)
    return sections


def _is_hunk_body_line(line: str) -> bool:
    return bool(line) and line[0] in (" ", "+", "-", "\\")


def _validate_and_clean_patch(raw: str) -> str | None:
    body = _extract_patch_body(raw)
    if not body:
        return None
    lines = body.split("\n")
    first_diff = next((i for i, l in enumerate(lines) if l.startswith("diff --git ")), None)
    if first_diff is None:
        return None
    lines = lines[first_diff:]
    sections = _split_sections(lines)
    if not sections:
        return None

    cleaned_sections: list[list[str]] = []
    for sec in sections:
        has_minus = any(x.startswith("--- ") for x in sec)
        has_plus = any(x.startswith("+++ ") for x in sec)
        has_hunk = any(_GIT_HUNK_HEADER_RE.match(x) for x in sec)
        if not (has_minus and has_plus and has_hunk):
            continue

        valid = True
        saw_hunk = False
        for line in sec:
            if line.startswith("diff --git "):
                continue
            if line.startswith(
                (
                    "new file mode ",
                    "deleted file mode ",
                    "old mode ",
                    "new mode ",
                    "similarity index ",
                    "rename from ",
                    "rename to ",
                    "index ",
                    "--- ",
                    "+++ ",
                )
            ):
                continue
            if line.startswith("@@"):
                if not _GIT_HUNK_HEADER_RE.match(line):
                    valid = False
                    break
                saw_hunk = True
                continue
            if saw_hunk and _is_hunk_body_line(line):
                continue
            if line == "" and saw_hunk:
                valid = False
                break
            valid = False
            break
        if valid:
            cleaned_sections.append(sec)

    if not cleaned_sections:
        return None
    out = "\n".join(line for sec in cleaned_sections for line in sec).rstrip("\n") + "\n"
    return out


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


def _load_demo_patch() -> str | None:
    if not settings.force_demo_patch:
        return None
    try:
        raw = Path(settings.demo_patch_file).read_text(encoding="utf-8")
    except Exception:
        return None
    return _validate_and_clean_patch(raw)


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
    log_agent_io(
        agent="coder",
        direction="input",
        request_id=state.request_id,
        bug_id=state.bug_id,
        payload={
            "attempt_count": state.attempt_count,
            "primary_file": primary_file,
            "configured_test_command": configured_test_command,
            "has_pr_head_bundle": bool(state.pr_head_file_bundle),
            "has_pr_diff": bool(state.pr_diff),
            "evaluator_feedback": (
                state.evaluator_logs.evaluator_feedback if state.evaluator_logs else None
            ),
            "evaluator_instructions": (
                state.evaluator_logs.evaluator_instructions_for_coder
                if state.evaluator_logs
                else None
            ),
        },
    )
    
    demo_patch = _load_demo_patch()
    patch_content: str | None = None
    is_placeholder = False

    llm: OpenRouterClient | None = None
    if settings.openrouter_api_key:
        llm = OpenRouterClient(
            model_name=settings.model_name,
            api_key=settings.openrouter_api_key.get_secret_value(),
        )

    if patch_content is None and llm is not None:
        await record_event(
            state.request_id,
            "coder",
            "thinking",
            data={"message": "Calling LLM to produce a unified diff."},
        )
        bundle = (state.pr_head_file_bundle or "").strip()
        raw_diff = state.pr_diff or ""
        retry = ""
        if state.attempt_count > 1 and state.evaluator_logs is not None:
            ev = state.evaluator_logs
            instr = (ev.evaluator_instructions_for_coder or "").strip()
            hint = ev.llm_summary_for_coder or f"{ev.evaluator_feedback}\n\n{ev.stack_trace}"
            retry = (
                (f"\n\nEvaluator instructions (required):\n{instr}\n" if instr else "")
                + f"\n\nPrevious failure — fix this:\n{hint}\n"
            )
        try:
            raw = await llm.complete_text(
                request_id=state.request_id,
                bug_id=state.bug_id,
                system_prompt=CODER_SYSTEM_PROMPT,
                user_prompt=(
                    CODER_USER_OUTPUT_SPEC
                    + f"Bug dossier (JSON):\n{json.dumps(dossier.model_dump(), indent=2)}\n\n"
                    + (
                        f"GitHub PR unified diff excerpts (base→head; paths and intent only — "
                        f"do NOT copy `-` or context lines from here; apply target is HEAD below):\n"
                        f"{raw_diff}\n\n"
                        if raw_diff.strip()
                        else ""
                    )
                    + (
                        f"PR head SHA: {state.pr_head_sha or 'unknown'}\n\n"
                        f"Current file contents at PR head (ONLY source for `-` and space-prefixed "
                        f"context; copy verbatim; `git apply` runs against this tree):\n{bundle}\n\n"
                        if bundle
                        else ""
                    )
                    + f"Tests run as: {configured_test_command}{retry}"
                ),
                timeout_seconds=120,
                max_tokens=8192,
                temperature=0.1,
            )
            log_cap = settings.stream_log_max_chars
            await record_event(
                state.request_id,
                "coder",
                "thinking",
                data={
                    "message": "OpenRouter raw reply (unified diff, before cleanup)",
                    "raw_openrouter_reply": raw[:log_cap],
                },
            )
            patch_content = _validate_and_clean_patch(raw)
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
            is_placeholder = True
        else:
            state.final_status = "FAIL"
            state.git_patch = None
            return state

    if demo_patch is not None:
        patch_content = demo_patch
        is_placeholder = False

    state.git_patch = GitPatch(
        target_branch=f"codesense/pr-{state.pr_number}/{state.request_id[:8]}",
        patch_content=patch_content,
        test_command_to_run="auto",  # stack_detector resolves the actual command at runtime
        is_placeholder=is_placeholder,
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
    log_agent_io(
        agent="coder",
        direction="output",
        request_id=state.request_id,
        bug_id=state.bug_id,
        payload={
            "status": "completed",
            "target_branch": state.git_patch.target_branch,
            "test_command_to_run": state.git_patch.test_command_to_run,
            "patch_line_count": len(state.git_patch.patch_content.splitlines()),
            "patch_content": state.git_patch.patch_content,
        },
    )

    return state
