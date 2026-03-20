from __future__ import annotations

import json
import logging
import re

from app.agent_io_log import log_agent_io
from app.config import file_config, settings
from app.events import record_event
from app.graph.state import GitPatch, WorkflowState
from app.integrations.llm_client import LLMClientError, OpenRouterClient

logger = logging.getLogger("codesense.coder")

# Git unified diff hunk header; models often emit invalid ``@@ ... @@`` placeholders.
_GIT_HUNK_HEADER_RE = re.compile(
    r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@(?: .*)?$"
)
# Parse a valid header to rewrite line counts (``git apply`` rejects count/body mismatch).
_HUNK_HEADER_PARSE_RE = re.compile(
    r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$"
)

CODER_SYSTEM_PROMPT = (
    "You are a precise code-patching tool. Your reply is parsed by a machine, not a human.\n\n"
    "OUTPUT CONTRACT — reply with ONLY a raw git unified diff (no markdown fences, no prose, "
    "no file path list before/after). The first non-empty line MUST be "
    "`diff --git a/<path> b/<path>`.\n\n"
    "Each changed file block MUST contain, in order:\n"
    "1) `diff --git a/<path> b/<path>` (same path spelling as in repo / bundle when given).\n"
    "2) `--- a/<path>` and `+++ b/<path>` matching (1), or `/dev/null` only for true add/remove.\n"
    "3) One or more hunks. Each hunk starts with EXACTLY: "
    "`@@ -<old_start>,<old_len> +<new_start>,<new_len> @@` "
    "where:\n"
    "   • old_len = number of hunk lines whose first character is SPACE or '-' (not '+').\n"
    "   • new_len = number of hunk lines whose first character is SPACE or '+' (not '-').\n"
    "   • Lines starting with `\\` (e.g. no newline at EOF) do not increment those counts.\n"
    "4) Every hunk body line MUST begin with ONE of: space, '+', '-' — never a bare empty line "
    "(use a line containing only a single space for a blank source line).\n\n"
    "Context lines ('-' removals) MUST match the PR HEAD file text exactly when the user message "
    "includes 'Current file contents at PR head' (including spaces, punctuation, LF line breaks). "
    "Use small, correct hunks; if unsure, include a few extra context lines that match the file.\n\n"
    "Omit `index …` unless you copy it from a real `git diff`; it is optional."
)

CODER_USER_OUTPUT_SPEC = """\
## Output format (required — entire assistant message)

Produce **one** unified diff only, from the first `diff --git` through the last hunk line.

- No ``` fences, no commentary, no bullet lists outside the patch.
- Hunk header counts **must** match the body: count `-` and ` ` lines for the left length;
  count `+` and ` ` lines for the right length.
- Do not insert blank lines inside a hunk; use a single-space line for an empty line of code.

---

"""


def _extract_unified_diff(raw: str) -> str | None:
    """
    Normalize LLM output into something ``git apply`` accepts.

    Models often prefix fences or suffix explanations; git then errors with
    ``patch with only garbage at line N`` if those lines stay in the patch file.
    """
    t = raw.strip().replace("\r\n", "\n").lstrip("\ufeff")
    if t.startswith("```"):
        fence = t.split("\n")
        fence = fence[1:] if fence else fence
        while fence and not fence[0].strip():
            fence = fence[1:]
        if fence and fence[-1].strip().startswith("```"):
            fence = fence[:-1]
        t = "\n".join(fence).strip()
    body_lines = t.split("\n")
    start: int | None = None
    for i, line in enumerate(body_lines):
        if line.startswith("diff --git "):
            start = i
            break
    if start is None:
        return None
    lines = body_lines[start:]

    def _unified_tail_ok(line: str) -> bool:
        if not line:
            return False
        if line.startswith(
            (
                "diff --git ",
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
            return True
        if line.startswith("@@") or line.startswith("\\"):
            return True
        if line.startswith("Binary files ") and " differ" in line:
            return True
        return line[0] in (" ", "+", "-")

    def _hunk_header_ok(line: str) -> bool:
        return bool(_GIT_HUNK_HEADER_RE.match(line.rstrip("\n")))

    def _body_line(line: str) -> bool:
        if not line:
            return False
        c0 = line[0]
        if c0 in " +":
            return not line.startswith("+++ ")
        if c0 == "-":
            return not line.startswith("--- ")
        if c0 == "\\":
            return True
        return c0 == " "

    while lines and not _unified_tail_ok(lines[-1]):
        lines.pop()

    out_bl: list[str] = []
    for i, line in enumerate(lines):
        if line == "" and out_bl:
            prev, nxt = out_bl[-1], lines[i + 1] if i + 1 < len(lines) else ""
            if prev and prev[0] in " +-" and nxt and nxt[0] in " +-":
                out_bl.append(" ")
                continue
            if (prev.startswith("--- ") and nxt.startswith("+++ ")) or (
                prev.startswith("+++ ") and nxt.startswith("@@")
            ):
                continue
        out_bl.append(line)
    lines = out_bl
    if not lines:
        return None

    repaired: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("@@") and not _hunk_header_ok(line):
            j = i + 1
            body_r: list[str] = []
            while j < len(lines):
                L = lines[j]
                if L.startswith("diff --git ") or L.startswith("@@"):
                    break
                if _body_line(L):
                    body_r.append(L)
                    j += 1
                    continue
                if L == "":
                    j += 1
                    continue
                break
            n_o = sum(1 for L in body_r if L[:1] in (" ", "-"))
            n_n = sum(1 for L in body_r if L[:1] in (" ", "+"))
            if n_o > 0 and n_n > 0:
                repaired.append(f"@@ -1,{n_o} +1,{n_n} @@")
            elif n_o == 0 and n_n > 0:
                repaired.append(f"@@ -0,0 +1,{n_n} @@")
            elif n_o > 0 and n_n == 0:
                repaired.append(f"@@ -1,{n_o} +0,0 @@")
            else:
                i = j
                continue
            repaired.extend(body_r)
            i = j
            continue
        repaired.append(line)
        i += 1
    lines = repaired

    synced: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.rstrip("\n")
        if not (line.startswith("@@") and _hunk_header_ok(stripped)):
            synced.append(line)
            i += 1
            continue
        m = _HUNK_HEADER_PARSE_RE.match(stripped)
        if not m:
            synced.append(line)
            i += 1
            continue
        old_s, new_s = int(m.group(1)), int(m.group(3))
        rest = m.group(5) or ""
        j = i + 1
        body_s: list[str] = []
        while j < len(lines):
            L = lines[j]
            if L.startswith("diff --git "):
                break
            if L.startswith("@@") and _hunk_header_ok(L.rstrip("\n")):
                break
            if L.startswith("--- ") and body_s:
                break
            if L.startswith("+++ ") and body_s:
                break
            if _body_line(L):
                body_s.append(L)
                j += 1
                continue
            break
        n_old = n_new = 0
        for L in body_s:
            if L.startswith("\\"):
                continue
            c0 = L[0]
            if c0 in (" ", "-"):
                n_old += 1
            if c0 in (" ", "+"):
                n_new += 1
        new_hdr = f"@@ -{old_s},{n_old} +{new_s},{n_new} @@"
        if rest:
            new_hdr += rest
        synced.append(new_hdr)
        synced.extend(body_s)
        i = j
    lines = synced

    sections: list[list[str]] = []
    cur: list[str] = []
    for line in lines:
        if line.startswith("diff --git "):
            if cur:
                sections.append(cur)
            cur = [line]
        elif cur:
            cur.append(line)
    if cur:
        sections.append(cur)
    if not sections:
        return None
    kept: list[list[str]] = []
    for s in sections:
        if any("Binary files " in x and " differ" in x for x in s):
            kept.append(s)
            continue
        if not any(_hunk_header_ok(x) for x in s):
            continue
        if not any(
            ("Binary files " in x and " differ" in x) or _body_line(x) for x in s
        ):
            continue
        kept.append(s)
    if not kept:
        logger.warning(
            "Rejecting patch: no file sections left after hunk validation (all empty or invalid @@)."
        )
        return None
    if len(kept) < len(sections):
        logger.info(
            "Patch cleanup: kept %d/%d file section(s); dropped empty or invalid blocks.",
            len(kept),
            len(sections),
        )
    lines = [ln for part in kept for ln in part]
    out = "\n".join(lines)
    if not out.endswith("\n"):
        out += "\n"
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


def _trunc(
    text: str,
    max_chars: int,
    *,
    reserve: int = 24,
    marker: str = "\n...<truncated>\n",
) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - reserve] + marker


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
        # Keep PR-head bundle + diff excerpt inside the model context budget (~max_prompt_pr_diff).
        cap = settings.max_prompt_pr_diff
        bundle = _trunc(
            (state.pr_head_file_bundle or "").strip(),
            min(160_000, cap - 8_000),
        )
        raw_diff = _trunc(
            state.pr_diff or "",
            max(4_000, cap - len(bundle) - 12_000),
        )
        retry = ""
        if state.attempt_count > 1 and state.evaluator_logs is not None:
            ev = state.evaluator_logs
            instr = (ev.evaluator_instructions_for_coder or "").strip()
            hint = _trunc(
                ev.llm_summary_for_coder
                or f"{ev.evaluator_feedback}\n\n{ev.stack_trace}",
                settings.max_prompt_stack,
                reserve=15,
                marker="\n...<truncated>",
            )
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
                        f"PR head SHA: {state.pr_head_sha or 'unknown'}\n\n"
                        f"Current file contents at PR head (apply target; every removal line "
                        f"with leading '-' must match this text exactly):\n{bundle}\n\n"
                        if bundle
                        else ""
                    )
                    + (
                        f"GitHub PR unified diff excerpts (base→head; reference for paths and style — "
                        f"your patch applies on top of HEAD, not base):\n{raw_diff}\n\n"
                        if raw_diff.strip()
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
            patch_content = _extract_unified_diff(raw)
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
