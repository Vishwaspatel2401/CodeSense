from __future__ import annotations

import difflib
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
    "You are a precise patch tool; the reply is machine-parsed.\n"
    "Output ONLY a raw git unified diff — no markdown fences, no prose, no file path list before/after. "
    "First non-empty line: `diff --git a/<path> b/<path>` using the same path spelling as the repo / bundle.\n\n"
    "Per changed file, in order: (1) `diff --git`, (2) `--- a/…` / `+++ b/…` matching (1) or "
    "`--- /dev/null` / `+++ b/…` (or the reverse) only for paths that do **not** appear in the "
    "PR-head file bundle; if the bundle already lists the file, use `--- a/<path>` / `+++ b/<path>` "
    "and real `-`/context from that snapshot.\n"
    "Then (3) one or more hunks.\n"
    "Hunk header `@@ -old_start,old_len +new_start,new_len @@`: old_len = count of hunk lines whose "
    "first character is SPACE or '-' (not '+'); new_len = count of lines starting with SPACE or '+' "
    "(not '-'). Lines starting with `\\` (e.g. no newline at EOF) do not add to those counts.\n"
    "Hunk body: each line begins with exactly one of space, '+', '-' — never a truly empty line "
    "(for a blank source line use one space). Multi-file: finish each file block; every new file "
    "must start at column 0 with `diff --git` (a space before `diff` merges the header into the prior "
    "hunk and breaks the patch).\n\n"
    "Remove lines (`-`) and context (leading space) must match the PR **HEAD** text in the user message "
    "under 'Current file contents at PR head' exactly — punctuation, trailing spaces, LFs. "
    "The GitHub base→head excerpt is pre-PR: do **not** copy '-' or context from it; use the "
    "head bundle only. Prefer small hunks with extra matching context when unsure.\n\n"
    "Processing (for your alignment, not your output): CodeSense keeps from the first `diff --git`, "
    "strips trailing non-diff text, may fix a mistaken ` diff --git` line, may turn a bogus "
    "`--- /dev/null` or `@@ -0,0` (empty-old) block into a real update when the head bundle "
    "already has that file, may resync bad `@@` counts from the body, drops invalid sections, then "
    "runs `git apply` on a fresh clone at PR **HEAD**. Omit `index …` unless copied from a real "
    "`git diff`."
)

CODER_USER_OUTPUT_SPEC = """\
## Output (whole assistant message = the patch)

- Exactly one unified diff: from the first `diff --git` through the last hunk line.
- No ``` fences, commentary, or lists outside the diff.
- Left side of `@@` must match the body: count lines beginning with space or '-'; right side: space or '+'.
- Do not insert blank lines inside a hunk; use a line that is only a single space for an empty source line.
- The base→head PR excerpt is for **paths and intent only**; `-` and context lines must come **only**
  from **Current file contents at PR head** (the large section above the test command).
- Multi-file: complete one `diff --git` block before the next; each new `diff --git` starts at column 0.
- Match the bundle **verbatim** (including trailing spaces) — mismatches cause `git apply` to fail at that line.
- Do not use `--- /dev/null` for a path that already exists in the head bundle; patch as a normal update.

---
"""


def _diff_body_line(line: str) -> bool:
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


def _parse_pr_head_bundle_files(bundle: str) -> dict[str, str]:
    """Map relpath → file body from the hunter-built PR head bundle (skips truncated sections)."""
    out: dict[str, str] = {}
    if not bundle.strip():
        return out
    segments = re.split(r"(?m)^===== ", bundle.lstrip("\n"))
    for seg in segments:
        if not seg.strip():
            continue
        nl = seg.find("\n")
        if nl == -1:
            continue
        header_line, body = seg[:nl], seg[nl + 1 :]
        m = re.match(r"^(.+?) \(PR head", header_line)
        if not m:
            continue
        path = m.group(1).strip()
        if "...<truncated>" in body:
            continue
        out[path] = body
    return out


def _file_lines_for_diff(text: str) -> list[str]:
    if not text:
        return []
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


# Horizontal / stray CR trimming for “model added extra trailing space” repair.
_WS_FIX_SUFFIX = " \t\r\x0b\x0c\u00a0"


def _repair_section_removal_lines(
    section: list[str], file_text: str | None
) -> list[str]:
    if file_text is None:
        return section
    file_lines = _file_lines_for_diff(file_text)
    out: list[str] = []
    i = 0
    while i < len(section):
        line = section[i]
        stripped = line.rstrip("\n")
        if line.startswith("@@") and _GIT_HUNK_HEADER_RE.match(stripped):
            m = _HUNK_HEADER_PARSE_RE.match(stripped)
            if not m:
                out.append(line)
                i += 1
                continue
            old_start = int(m.group(1))
            old_len_raw = m.group(2)
            old_len = int(old_len_raw) if old_len_raw else 1
            out.append(line)
            i += 1
            if old_start == 0 and old_len == 0:
                while i < len(section):
                    L = section[i]
                    if L.startswith("@@") and _GIT_HUNK_HEADER_RE.match(
                        L.rstrip("\n")
                    ):
                        break
                    if L.startswith("diff --git "):
                        break
                    out.append(L)
                    i += 1
                continue
            old_idx = old_start - 1
            while i < len(section):
                L = section[i]
                if L.startswith("@@") and _GIT_HUNK_HEADER_RE.match(L.rstrip("\n")):
                    break
                if L.startswith("diff --git "):
                    break
                if not _diff_body_line(L):
                    out.append(L)
                    i += 1
                    continue
                if L.startswith("\\"):
                    out.append(L)
                    i += 1
                    continue
                c0 = L[0]
                if c0 in (" ", "-"):
                    if 0 <= old_idx < len(file_lines):
                        expected = file_lines[old_idx]
                        payload = L[1:]
                        exp_s = expected.rstrip(_WS_FIX_SUFFIX)
                        pay_s = payload.rstrip(_WS_FIX_SUFFIX)
                        if payload != expected and pay_s == exp_s and expected == exp_s:
                            L = c0 + expected
                    old_idx += 1
                out.append(L)
                i += 1
            continue
        out.append(line)
        i += 1
    return out


def _plusplus_b_path(section: list[str]) -> str | None:
    for line in section:
        s = line.rstrip("\r\n")
        if s.startswith("+++ b/"):
            return s[6:].strip() or None
    return None


def _has_dev_null_source(section: list[str]) -> bool:
    return any(line.rstrip("\r\n") == "--- /dev/null" for line in section)


def _has_empty_old_side(section: list[str]) -> bool:
    """True when every ``@@`` hunk claims old_len == 0 (model treats existing file as empty)."""
    found_hunk = False
    for line in section:
        m = _HUNK_HEADER_PARSE_RE.match(line.rstrip("\n"))
        if not m:
            continue
        found_hunk = True
        old_len = int(m.group(2)) if m.group(2) is not None else 1
        if old_len != 0:
            return False
    return found_hunk


def _collect_plus_payloads_after_plusplus(section: list[str]) -> list[str] | None:
    """Lines of intended file content from '+' hunk lines only; None if mixed with -/context."""
    out: list[str] = []
    after_plusplus = False
    for line in section:
        if line.startswith("+++ "):
            after_plusplus = True
            continue
        if not after_plusplus:
            continue
        if line.startswith("diff --git "):
            break
        if line.startswith("@@"):
            continue
        if line.startswith("--- ") or line.startswith("+++ "):
            continue
        if line.startswith("\\"):
            continue
        if not line:
            return None
        c0 = line[0]
        if c0 in " -":
            return None
        if c0 != "+" or line.startswith("+++"):
            return None
        out.append(line[1:])
    return out if out else None


def _rewrite_dev_null_section_using_bundle(
    path: str, old_text: str, section: list[str]
) -> list[str] | None:
    """
    Replace a spurious ``--- /dev/null`` block with a real ``--- a/`` / ``+++ b/`` diff
    generated from PR head content → model's '+' lines.
    """
    new_lines = _collect_plus_payloads_after_plusplus(section)
    if new_lines is None:
        return None
    old_l = _file_lines_for_diff(old_text)
    chunk = "".join(
        difflib.unified_diff(
            old_l,
            new_lines,
            f"a/{path}",
            f"b/{path}",
            n=3,
            lineterm="\n",
        )
    ).strip()
    if not chunk:
        if old_l == new_lines:
            return []
        return None
    body = chunk.split("\n")
    return [f"diff --git a/{path} b/{path}"] + body


def _repair_missing_file_headers(lines: list[str]) -> list[str]:
    """Inject missing --- a/ and +++ b/ lines after diff --git when LLM omits them.
    Also synthesizes a @@ hunk header when diff body lines appear before the first @@.
    """
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("diff --git "):
            out.append(line)
            i += 1
            continue
        m = re.match(r"^diff --git a/(.+) b/(.+)$", line)
        out.append(line)
        i += 1
        # Collect mode/index lines
        while i < len(lines) and lines[i].startswith(
            ("new file mode ", "deleted file mode ", "old mode ", "new mode ",
             "similarity index ", "rename from ", "rename to ", "index ")
        ):
            out.append(lines[i])
            i += 1
        # Check if --- / +++ are present
        has_minus = i < len(lines) and lines[i].startswith("--- ")
        if not has_minus and m and i < len(lines) and lines[i].startswith("@@"):
            path = m.group(1)
            out.append(f"--- a/{path}")
            out.append(f"+++ b/{path}")
        # After +++ line, check for orphaned body lines before first @@
        elif has_minus and m:
            # Emit the --- line
            out.append(lines[i]); i += 1
            # Emit the +++ line if present
            if i < len(lines) and lines[i].startswith("+++ "):
                out.append(lines[i]); i += 1
            # Collect any orphaned body lines before first @@
            orphans: list[str] = []
            while i < len(lines) and not lines[i].startswith("@@") and not lines[i].startswith("diff --git "):
                l = lines[i]
                if l[:1] in ("+", "-", " "):
                    orphans.append(l)
                    i += 1
                else:
                    break
            if orphans:
                n_old = sum(1 for l in orphans if l[:1] in (" ", "-"))
                n_new = sum(1 for l in orphans if l[:1] in (" ", "+"))
                out.append(f"@@ -1,{n_old} +1,{n_new} @@")
                out.extend(orphans)
    return out


def _repair_bogus_adds_using_bundle(
    lines: list[str], files: dict[str, str]
) -> list[str]:
    """
    Rewrite file sections where the model treated an **existing** HEAD file as new/empty.

    Catches two patterns:
    1. ``--- /dev/null`` for a path that exists in the head bundle.
    2. ``--- a/<path>`` with all hunks ``@@ -0,0 +…`` and only ``+`` lines — the model
       set old_len=0, meaning "file is empty," but HEAD has content.
    """
    if not files:
        return lines
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("diff --git "):
            out.append(line)
            i += 1
            continue
        m = re.match(r"^diff --git a/(.+) b/(.+)$", line)
        section: list[str] = [line]
        i += 1
        while i < len(lines) and not lines[i].startswith("diff --git "):
            section.append(lines[i])
            i += 1
        if not m or m.group(1) != m.group(2):
            out.extend(section)
            continue
        path = m.group(1)
        if path not in files or _plusplus_b_path(section) != path:
            out.extend(section)
            continue
        needs_rewrite = _has_dev_null_source(section) or _has_empty_old_side(section)
        if needs_rewrite:
            rebuilt = _rewrite_dev_null_section_using_bundle(path, files[path], section)
            if rebuilt is not None:
                if rebuilt:
                    logger.info(
                        "Patch repair: rewrote bogus add/empty-old as update",
                        extra={"path": path, "stage": "coder_patch_repair"},
                    )
                    out.extend(rebuilt)
                continue
        out.extend(section)
    return out


def _repair_removal_lines_from_bundle(
    lines: list[str], files: dict[str, str]
) -> list[str]:
    if not files:
        return lines
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("diff --git "):
            out.append(line)
            i += 1
            continue
        m = re.match(r"^diff --git a/(.+) b/(.+)$", line)
        section: list[str] = [line]
        i += 1
        while i < len(lines) and not lines[i].startswith("diff --git "):
            section.append(lines[i])
            i += 1
        if not m or m.group(1) != m.group(2):
            out.extend(section)
            continue
        path = m.group(1)
        is_new = any(x.startswith("--- /dev/null") for x in section)
        if is_new:
            bundle_text: str | None = None
        elif path in files:
            bundle_text = files[path]
        else:
            bundle_text = None
        out.extend(_repair_section_removal_lines(section, bundle_text))
    return out


def _extract_unified_diff(
    raw: str, *, pr_head_bundle: str | None = None
) -> str | None:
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

    # Models often paste the next file's header with a single leading space so it looks like a
    # context line inside the previous hunk; ``git apply`` then mis-parses or targets wrong paths.
    lines = [
        line[1:] if line.startswith(" diff --git") else line for line in lines
    ]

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
                if _diff_body_line(L):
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
            if _diff_body_line(L):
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

    lines = _repair_missing_file_headers(lines)

    if pr_head_bundle and pr_head_bundle.strip():
        bundle_files = _parse_pr_head_bundle_files(pr_head_bundle)
        if bundle_files:
            lines = _repair_bogus_adds_using_bundle(lines, bundle_files)
            lines = _repair_removal_lines_from_bundle(lines, bundle_files)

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
            ("Binary files " in x and " differ" in x) or _diff_body_line(x) for x in s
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
            patch_content = _extract_unified_diff(
                raw, pr_head_bundle=state.pr_head_file_bundle
            )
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
