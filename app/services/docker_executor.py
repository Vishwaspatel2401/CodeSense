from __future__ import annotations

"""
Evaluation uses the **local Docker daemon** (``docker.from_env()``) on the machine that runs the
FastAPI app. Git clone/fetch/checkout happen in a **host temp directory** first; containers then
bind-mount that directory to ``/workspace``. Docker Desktop (or Linux dockerd) must be running
when you start ``uvicorn`` locally.

The job sandbox container tails ``/workspace/codesense_sandbox.log`` as PID1; each ``docker exec``
tees clone/patch/test output into that file so ``docker logs <container>`` matches the API stream.

The tests run twice with the same commands: on the untouched PR code, then on the patched code.
``app/services/verdict.py`` compares the two runs.

After clone + patch, YAML from the repo (``codesense.yaml``, ``docker-compose*.yml``, etc.) can be
sent to the LLM to infer per-stack test commands when ``OPENROUTER_API_KEY`` is set. Otherwise:
patch override → repo ``codesense.yaml`` → stack detection.
"""

import asyncio
import base64
import io
import json
import logging
import re
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.config import (
    FileConfig,
    SandboxConfig,
    explicit_sandbox_image_in_raw,
    explicit_testing_command_in_raw,
    file_config,
    resolve_codesense_yaml_from_workdir,
    settings,
)
from app.events import record_event
from app.graph.state import ChangedFile
from app.integrations.github_api import fetch_pr_checkout
from app.services.stack_detector import StackConfig, detect_all_stacks
from app.services.verdict import Results, judge, parse_junit

logger = logging.getLogger("codesense.docker_executor")

# Labels so we can force-remove any sandbox containers left for a job after GitHub reporting.
SANDBOX_JOB_LABEL = "codesense.request_id"
SANDBOX_ROLE_LABEL = "codesense.role"

# Job sandbox: PID1 tails this file so ``docker logs <container>`` shows clone/patch/test output
# (otherwise only ``docker exec`` streams to the API and Docker Desktop stays empty).
SANDBOX_CONSOLE_LOG_NAME = "codesense_sandbox.log"
SANDBOX_CONSOLE_LOG_PATH = f"/workspace/{SANDBOX_CONSOLE_LOG_NAME}"

# Two copies of the repo take turns at /workspace/repo, so both runs see the same paths.
_ORIGINAL_COPY = "/workspace/.codesense_original"
_PATCHED_COPY = "/workspace/.codesense_patched"
_REPORT_DIR = "/workspace/.codesense_reports"
_MAX_REPORT_BYTES = 20_000_000
_MAX_BEFORE_LOG_CHARS = 20_000

# Shared shell preamble for clone/patch ``docker exec`` scripts (ensure git in minimal images).
_SH_ENSURE_GIT_PREFIX = r"""
    set -e
    if ! command -v git >/dev/null 2>&1; then
      if [ -f /etc/debian_version ]; then
        export DEBIAN_FRONTEND=noninteractive
        export TERM=dumb
        apt-get update -y && apt-get install -y git ca-certificates
      elif [ -f /etc/alpine-release ]; then
        apk add --no-cache git ca-certificates
      else
"""
_SH_ENSURE_GIT_SUFFIX = r"""      fi
    fi
"""
_SH_CLONE_GIT_INSTALL_ELSE = '        echo "__CS_EVT__git_install_failed"\n        exit 210\n'
_SH_PATCH_GIT_INSTALL_ELSE = "        exit 210\n"


def sandbox_container_labels(request_id: str, role: str) -> dict[str, str]:
    return {SANDBOX_JOB_LABEL: request_id, SANDBOX_ROLE_LABEL: role}


def restart_job_sandbox_containers(request_id: str, *, timeout_seconds: int = 30) -> int:
    """
    Restart Docker containers tagged for this job (best-effort).

    Used between evaluator retries so PID1 / exec state on the per-job sandbox does not carry
    over; always pair with :func:`remove_job_sandbox_containers` if the next run creates a new
    container (avoids duplicate ``codesense.request_id`` labels on the daemon).
    """
    try:
        import docker  # type: ignore
    except Exception:
        return 0
    client = None
    restarted = 0
    try:
        client = docker.from_env()
    except Exception as exc:
        logger.warning(
            "Docker unavailable for job container restart",
            extra={"request_id": request_id, "error": str(exc)},
        )
        return 0
    try:
        filt = {"label": f"{SANDBOX_JOB_LABEL}={request_id}"}
        for c in client.containers.list(all=True, filters=filt):
            try:
                c.restart(timeout=timeout_seconds)
                restarted += 1
            except Exception as exc:
                logger.warning(
                    "Failed to restart sandbox container",
                    extra={
                        "request_id": request_id,
                        "container_id": getattr(c, "short_id", ""),
                        "error": str(exc),
                    },
                )
        if restarted:
            logger.info(
                "Sandbox job container restart",
                extra={"request_id": request_id, "restarted_count": restarted},
            )
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
    return restarted


def remove_job_sandbox_containers(request_id: str) -> None:
    """Remove Docker containers tagged for this job (best-effort). Call after PR/reporting."""
    try:
        import docker  # type: ignore
    except Exception:
        return
    client = None
    try:
        client = docker.from_env()
    except Exception as exc:
        logger.warning(
            "Docker unavailable for job container cleanup",
            extra={"request_id": request_id, "error": str(exc)},
        )
        return
    removed = 0
    try:
        filt = {"label": f"{SANDBOX_JOB_LABEL}={request_id}"}
        for c in client.containers.list(all=True, filters=filt):
            try:
                c.remove(force=True)
                removed += 1
            except Exception as exc:
                logger.warning(
                    "Failed to remove sandbox container",
                    extra={
                        "request_id": request_id,
                        "container_id": getattr(c, "short_id", ""),
                        "error": str(exc),
                    },
                )
        if removed:
            logger.info(
                "Sandbox job container cleanup",
                extra={"request_id": request_id, "removed_count": removed},
            )
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def recycle_job_sandbox_after_failed_evaluator_attempt(request_id: str) -> None:
    """
    After a failed evaluator attempt when the workflow will retry: restart labeled job
    sandboxes, then remove them.

    ``execute_patch_in_sandbox`` starts a new container on each run; without this, stale
    containers keep the same ``codesense.request_id`` label and can accumulate or leave the
    daemon in a bad state for the next attempt.
    """
    restart_job_sandbox_containers(request_id)
    remove_job_sandbox_containers(request_id)


@dataclass(slots=True)
class SandboxExecutionResult:
    success: bool
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: float
    error_type: str | None = None
    error_message: str | None = None
    error_classification: str | None = None
    failed_step_id: str | None = None
    # What was tested: the PR commit, plus the files the patch changed (None = not recorded).
    head_sha: str | None = None
    head_ref: str | None = None
    head_repo_full_name: str | None = None
    changed_files: list[ChangedFile] | None = None
    # ``success`` only means the commands exited 0 and nothing got worse. The fix is proven
    # only when ``fixed_tests`` is not empty; otherwise ``unverified_reason`` says why.
    fixed_tests: list[str] = field(default_factory=list)
    unverified_reason: str | None = None


def _truncate(text: str, *, limit: int | None = None) -> str:
    cap = limit if limit is not None else settings.stream_log_max_chars
    if len(text) <= cap:
        return text
    return text[: cap - 24] + "\n...<truncated>"


def _auth_clone_url(clone_url: str, token: str | None) -> str:
    if not token:
        return clone_url
    if clone_url.startswith("https://"):
        return clone_url.replace("https://", f"https://x-access-token:{token}@", 1)
    return clone_url


def _put_codesense_patch_into_workspace(container: Any, patch_content: str) -> None:
    """
    Ensure ``/workspace/.codesense_patch/codesense.patch`` exists inside the job container.

    When the API runs inside Docker and bind-mounts a temp dir from *inside* that container,
    files written on the host side before ``containers.run`` may not appear in the sandbox
    (the daemon mounts a path on the Docker VM, not the API container's overlay). Cloning in
    the sandbox still works because it writes through the mount. ``docker put_archive`` writes
    through the same mount so ``git apply`` can see the patch.
    """
    raw = patch_content.encode("utf-8")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        arcname = ".codesense_patch/codesense.patch"
        info = tarfile.TarInfo(name=arcname)
        info.size = len(raw)
        tf.addfile(info, io.BytesIO(raw))
    buf.seek(0)
    data = buf.read()
    if not container.put_archive("/workspace", data):
        raise RuntimeError("docker put_archive for codesense.patch returned False")


def _sandbox_apt_env() -> dict[str, str]:
    """Avoid debconf/TERM prompts when apt runs in minimal Docker sessions."""
    return {
        "DEBIAN_FRONTEND": "noninteractive",
        "TERM": "dumb",
        "LC_ALL": "C.UTF-8",
    }


def _merge_exec_env(
    *parts: dict[str, str] | None,
) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in parts:
        if p:
            out.update(p)
    return out


def _maybe_mirror_exec_for_docker_logs(shell_script: str, log_path: str) -> str:
    """
    Append combined stdout/stderr of the inner script to ``log_path`` while preserving the
    original exit code. Job containers run ``tail -f`` on this file as PID1 so
    ``docker logs`` matches what the API captures from ``docker exec``.
    """
    b64 = base64.b64encode(shell_script.encode("utf-8")).decode("ascii")
    inner = (
        f"inner=$(echo {shlex.quote(b64)} | base64 -d); "
        f'eval "$inner" 2>&1 | tee -a {shlex.quote(log_path)}; '
        f"exit ${{PIPESTATUS[0]}}"
    )
    mirrored = f"bash -ceuo pipefail {shlex.quote(inner)}"
    return (
        f"if command -v bash >/dev/null 2>&1; then {mirrored}; "
        f"else exec sh -c {shlex.quote(shell_script)}; fi"
    )


def _exec_sh_in_container(
    container: Any,
    shell_script: str,
    *,
    workdir: str,
    environment: dict[str, str] | None,
    timeout_seconds: int,
    emit: Callable[[dict[str, Any]], None],
    scm_markers: dict[str, str],
    request_id: str,
    bug_id: str,
    mirror_log_path: str | None = None,
) -> tuple[int, str]:
    """Run ``sh -c`` in an existing container; stream chunks, emit SCM markers, return exit + output."""
    if mirror_log_path:
        shell_script = _maybe_mirror_exec_for_docker_logs(shell_script, mirror_log_path)
    api = container.client.api
    merged = _merge_exec_env(_sandbox_apt_env(), environment)
    env_list = [f"{k}={v}" for k, v in merged.items()] if merged else None
    exec_id = api.exec_create(
        container.id,
        ["sh", "-c", shell_script],
        workdir=workdir,
        environment=env_list,
        stdout=True,
        stderr=True,
    )

    result: dict[str, tuple[int, str] | None] = {"v": None}
    thread_exc: dict[str, BaseException] = {}

    def _worker() -> None:
        parts: list[str] = []
        try:
            stream = api.exec_start(exec_id, stream=True, demux=True)
            for chunk in stream:
                if not chunk:
                    continue
                out_b, err_b = chunk
                for raw in (out_b, err_b):
                    if not raw:
                        continue
                    text = raw.decode("utf-8", errors="replace")
                    parts.append(text)
                    for marker, msg in scm_markers.items():
                        if marker in text:
                            emit({"message": msg})
            ins = api.exec_inspect(exec_id)
            sc = int(ins.get("ExitCode", 1))
            result["v"] = (sc, "".join(parts))
        except BaseException as exc:
            thread_exc["e"] = exc

    th = threading.Thread(target=_worker, name="codesense-sandbox-exec", daemon=True)
    th.start()
    th.join(timeout=timeout_seconds)
    if th.is_alive():
        logger.warning(
            "Sandbox exec timed out; killing job container",
            extra={"request_id": request_id, "bug_id": bug_id},
        )
        try:
            container.kill()
        except Exception:
            pass
        th.join(timeout=3.0)
        return 97, "Sandbox command timed out.\n"

    if "e" in thread_exc:
        raise thread_exc["e"]
    v = result["v"]
    if v is None:
        return 97, ""
    return v


def _container_sh(
    container: Any,
    script: str,
    *args: str,
    workdir: str = "/workspace",
    environment: dict[str, str] | None = None,
) -> bytes:
    """Run one of our own short scripts in the container; return stdout or raise."""
    res = container.exec_run(
        ["sh", "-c", script, "sh", *args], workdir=workdir, environment=environment, demux=True
    )
    out, err = res.output
    if res.exit_code != 0:
        detail = (err or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"sandbox script exited {res.exit_code}: {detail[:500]}")
    return out or b""


def _paths(listing: bytes) -> set[str]:
    return {p.decode("utf-8", errors="replace") for p in listing.split(b"\0") if p}


def _read_reports(container: Any, phase: str, command_count: int) -> Results:
    """Collect the pytest reports of one run. A missing or broken report counts as no results."""
    results: Results = {}
    for index in range(command_count):
        try:
            xml = _container_sh(
                container,
                'test ! -f "$1" || head -c "$2" "$1"',
                f"{_REPORT_DIR}/{phase}/{index}.xml",
                str(_MAX_REPORT_BYTES),
            )
            if xml:
                results.update(parse_junit(xml, index))
        except (RuntimeError, ValueError) as exc:
            logger.warning("Could not read test report", extra={"error": str(exc)})
    return results


def _pytest_report_env(phase: str, index: int) -> dict[str, str]:
    """Make any pytest started by the command also write a machine-readable report."""
    return {
        "PYTEST_ADDOPTS": (
            f"--junitxml={_REPORT_DIR}/{phase}/{index}.xml -o junit_family=xunit1"
        )
    }


def _capture_changed_files(container: Any) -> list[ChangedFile]:
    """
    Read back the files the patch changed. Call right after ``git apply`` and before any PR
    code runs, so files that the tests write are not included.

    Reads through the container because the host may not see the bind mount (see
    :func:`_put_codesense_patch_into_workspace`). Uses a copy of the git index, so the tests
    still see an ordinary uncommitted change.
    """

    def run(script: str, *args: str) -> bytes:
        return _container_sh(
            container,
            script,
            *args,
            workdir="/workspace/repo",
            environment={"GIT_INDEX_FILE": "/workspace/.codesense_patch/index"},
        )

    # -f: the patch may add a file that .gitignore matches.
    listing = run(
        'cp .git/index "$GIT_INDEX_FILE" && git add -A -f && '
        "git diff-index --cached --no-renames -z HEAD"
    )
    # Format: ":<old mode> <new mode> <old sha> <new sha> <status>\0<path>\0" per file.
    fields = listing.decode("utf-8").split("\0")[:-1]
    files: list[ChangedFile] = []
    for meta, path in zip(fields[::2], fields[1::2], strict=True):
        old_mode, new_mode, _old_sha, new_sha, status = meta.lstrip(":").split(" ")
        if status == "D":
            files.append(ChangedFile(path=path, mode=old_mode))
            continue
        content = run('git cat-file blob "$1"', new_sha)
        files.append(
            ChangedFile(
                path=path,
                mode=new_mode,
                content_b64=base64.b64encode(content).decode("ascii"),
            )
        )
    return files


def _run_cmd(
    args: list[str], *, cwd: Path, timeout_seconds: int
) -> tuple[int, str, str]:
    proc = subprocess.run(
        args,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _classify_error(error_type: str | None) -> str | None:
    if not error_type:
        return None

    timeout_errors = {"timeout"}
    infra_errors = {"docker_sdk_missing", "docker_error", "checkout_failed"}
    scm_errors = {"git_clone_failed", "git_fetch_failed", "git_checkout_failed"}
    patch_errors = {"patch_check_failed", "patch_apply_failed"}
    runtime_errors = {
        "container_error",
        "test_command_failed",
        "tests_got_worse",
        "evaluator_step_exec_failed",
    }

    if error_type in timeout_errors:
        return "timeout"
    if error_type in infra_errors:
        return "infrastructure"
    if error_type in scm_errors:
        return "scm"
    if error_type in patch_errors:
        return "patch"
    if error_type in runtime_errors:
        return "runtime"
    return "unknown"


def _result(
    *,
    success: bool,
    exit_code: int,
    stdout: str,
    stderr: str,
    start: float,
    error_type: str | None = None,
    error_message: str | None = None,
    failed_step_id: str | None = None,
    changed_files: list[ChangedFile] | None = None,
    fixed_tests: list[str] | None = None,
    unverified_reason: str | None = None,
) -> SandboxExecutionResult:
    return SandboxExecutionResult(
        success=success,
        exit_code=exit_code,
        stdout=_truncate(stdout),
        stderr=_truncate(stderr),
        duration_ms=round((time.perf_counter() - start) * 1000, 2),
        error_type=error_type,
        error_message=error_message,
        error_classification=_classify_error(error_type),
        failed_step_id=failed_step_id,
        changed_files=changed_files,
        fixed_tests=fixed_tests or [],
        unverified_reason=unverified_reason,
    )


def _stack_label(stack: StackConfig) -> str:
    return f"{stack.language}{'/' + stack.subdir if stack.subdir else ''}"


def _resolve_stack_full_command(
    stack: StackConfig,
    merged_config: FileConfig,
    raw_yaml: dict | None,
    patch_test_command: str,
    llm_test_command: str | None,
) -> tuple[str, str]:
    """
    Build the shell command used to run tests for one stack.

    Returns ``(full_cmd, cmd_source)`` with source describing resolution order:
    patch override → LLM → ``codesense.yaml`` → stack detector default.
    """
    effective_setup = (
        merged_config.sandbox.setup_command
        if merged_config.sandbox.setup_command is not None
        else (stack.setup_command or "")
    ).strip()
    pt = (patch_test_command or "").strip()
    if pt and pt.lower() != "auto":
        chosen_test = pt
        cmd_source = "patch override"
    elif llm_test_command:
        chosen_test = llm_test_command.strip()
        cmd_source = "llm inference"
    elif explicit_testing_command_in_raw(raw_yaml):
        chosen_test = merged_config.testing.command.strip()
        cmd_source = "codesense.yaml.testing.command"
    else:
        chosen_test = stack.test_command
        cmd_source = "stack detector"
    full_cmd = (
        f"{effective_setup} && {chosen_test}" if effective_setup else chosen_test
    )
    return full_cmd, cmd_source


def _collect_repo_yaml_texts(workdir: Path) -> str:
    """Read YAML files from the checked-out repo (same tree mounted at /workspace in containers)."""
    parts: list[str] = []
    for name in (
        "codesense.yaml",
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yml",
        "compose.yaml",
    ):
        path = workdir / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) > 60_000:
            text = text[:60_000] + "\n...<truncated>"
        parts.append(f"=== {name} ===\n{text}")
    return "\n\n".join(parts)


def _norm_subdir(v: Any) -> str | None:
    if v is None or v == "":
        return None
    return str(v)


def _parse_llm_stack_test_commands(
    text: str, stacks: list[StackConfig]
) -> dict[str, str] | None:
    t = text.strip()
    if t.startswith("```"):
        lines = t.split("\n")
        lines = lines[1:] if lines else lines
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        t = "\n".join(lines).strip()
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(t[start : end + 1])
    except json.JSONDecodeError:
        return None
    arr = data.get("stacks") if isinstance(data, dict) else None
    if not isinstance(arr, list):
        return None
    out: dict[str, str] = {}
    for s in stacks:
        for item in arr:
            if not isinstance(item, dict):
                continue
            if item.get("language") != s.language:
                continue
            if _norm_subdir(item.get("subdir")) != s.subdir:
                continue
            tc = item.get("test_command")
            if isinstance(tc, str) and tc.strip():
                out[_stack_label(s)] = tc.strip()
            break
    return out if out else None


def _llm_infer_test_commands_from_yaml(
    *,
    workdir: Path,
    stacks: list[StackConfig],
    request_id: str,
    bug_id: str,
) -> dict[str, str] | None:
    if not settings.openrouter_api_key:
        return None
    combined = _collect_repo_yaml_texts(workdir)
    if not combined.strip():
        return None
    from app.integrations.llm_client import LLMClientError, OpenRouterClient

    stacks_desc = "\n".join(
        f"- label={_stack_label(s)!r} language={s.language!r} subdir={s.subdir!r}"
        for s in stacks
    )
    try:
        client = OpenRouterClient(
            model_name=settings.model_name,
            api_key=settings.openrouter_api_key.get_secret_value(),
        )
        raw = client.complete_text_sync(
            request_id=request_id,
            bug_id=bug_id,
            system_prompt=(
                "Read the YAML files and infer one shell test command per stack. "
                "Reply with JSON only, no markdown."
            ),
            user_prompt=(
                f"{combined}\n\n"
                f"Match these stacks (language + subdir; subdir null means repo root):\n"
                f"{stacks_desc}\n\n"
                '{"stacks":[{"language":"python","subdir":null,"test_command":"python -m pytest -q"}]}'
            ),
            timeout_seconds=90,
            max_tokens=2048,
            temperature=0.1,
        )
        return _parse_llm_stack_test_commands(raw, stacks)
    except LLMClientError:
        return None
    except Exception:
        return None


def _run_container_for_stack(
    detected: StackConfig,
    workdir: Path,
    merged_config: FileConfig,
    raw_yaml: dict | None,
    patch_test_command: str,
    llm_test_command: str | None,
    request_id: str,
    bug_id: str,
    repo_full_name: str,
    *,
    job_container: Any | None = None,
    emit_event: Callable[[dict[str, Any]], None] | None = None,
    exec_mirror_log_path: str | None = None,
    environment: dict[str, str] | None = None,
) -> SandboxExecutionResult:
    """
    Run tests for one stack in either a dedicated short-lived container (legacy)
    or via ``exec`` into the shared per-job sandbox container.
    """
    import docker  # type: ignore
    from docker.errors import APIError, ContainerError, DockerException, ImageNotFound  # type: ignore

    sandbox = merged_config.sandbox
    label = _stack_label(detected)
    # Legacy per-stack containers bind only ``repo_root`` to ``/workspace``.
    # The shared job container binds the parent dir so the repo is ``/workspace/repo``.
    if job_container is not None:
        effective_workdir = (
            f"/workspace/repo/{detected.subdir}"
            if detected.subdir
            else "/workspace/repo"
        )
    else:
        effective_workdir = (
            f"/workspace/{detected.subdir}" if detected.subdir else "/workspace"
        )

    image = (
        merged_config.sandbox.image
        if explicit_sandbox_image_in_raw(raw_yaml)
        else detected.image
    )

    full_cmd, _ = _resolve_stack_full_command(
        detected,
        merged_config,
        raw_yaml,
        patch_test_command,
        llm_test_command,
    )
    # Shared job container mounts the repo at ``/workspace/repo`` (not ``/workspace``).
    if job_container is not None:
        full_cmd = re.sub(
            r"PYTHONPATH=/workspace(?!/repo)",
            "PYTHONPATH=/workspace/repo",
            full_cmd,
        )

    emit = emit_event or (lambda _p: None)
    start = time.perf_counter()

    if job_container is not None:
        test_script = f"set -e\n{full_cmd}"
        try:
            status_code, logs = _exec_sh_in_container(
                job_container,
                test_script,
                workdir=effective_workdir,
                environment=environment,
                timeout_seconds=int(sandbox.timeout_seconds),
                emit=emit,
                scm_markers={},
                request_id=request_id,
                bug_id=bug_id,
                mirror_log_path=exec_mirror_log_path,
            )
        except (DockerException, APIError) as exc:
            return SandboxExecutionResult(
                success=False,
                exit_code=98,
                stdout="",
                stderr=str(exc),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error_type="docker_error",
                error_message=f"[{label}] Docker exec failed: {exc}",
                error_classification="infrastructure",
            )

        success = status_code == 0
        return SandboxExecutionResult(
            success=success,
            exit_code=status_code,
            stdout=_truncate(logs),
            stderr="",
            duration_ms=round((time.perf_counter() - start) * 1000, 2),
            error_type=None if success else "test_command_failed",
            error_message=(
                None if success else f"[{label}] Sandbox test command exited non-zero."
            ),
            error_classification=None if success else "runtime",
        )

    container = None
    client = None

    try:
        client = docker.from_env()
        try:
            client.images.get(image)
        except ImageNotFound:
            logger.info(
                "Sandbox image missing locally; pulling",
                extra={
                    "request_id": request_id,
                    "bug_id": bug_id,
                    "stage": "sandbox_prepare",
                    "status": "running",
                    "data": {
                        "repo_full_name": repo_full_name,
                        "image": image,
                        "stack": label,
                    },
                },
            )
            client.images.pull(image)

        container = client.containers.run(
            image=image,
            command=["sh", "-c", full_cmd],
            working_dir=effective_workdir,
            volumes={str(workdir): {"bind": "/workspace", "mode": "rw"}},
            detach=True,
            stderr=True,
            stdout=True,
            network_disabled=not sandbox.network_enabled,
            mem_limit=f"{sandbox.memory_limit_mb}m",
            nano_cpus=int(sandbox.cpu_limit * 1_000_000_000),
            labels=sandbox_container_labels(request_id, f"sandbox_test:{label}"),
        )

        result = container.wait(timeout=sandbox.timeout_seconds)
        status_code = int(result.get("StatusCode", 1))
        logs = container.logs(stdout=True, stderr=True).decode("utf-8", errors="replace")

        return SandboxExecutionResult(
            success=status_code == 0,
            exit_code=status_code,
            stdout=_truncate(logs),
            stderr="",
            duration_ms=round((time.perf_counter() - start) * 1000, 2),
            error_type=None if status_code == 0 else "test_command_failed",
            error_message=(
                None if status_code == 0
                else f"[{label}] Sandbox test command exited non-zero."
            ),
            error_classification=None if status_code == 0 else "runtime",
        )

    except ContainerError as exc:
        raw_stderr = exc.stderr
        if isinstance(raw_stderr, bytes):
            logs = raw_stderr.decode("utf-8", errors="replace")
        elif isinstance(raw_stderr, str):
            logs = raw_stderr
        else:
            logs = ""
        return SandboxExecutionResult(
            success=False,
            exit_code=int(exc.exit_status),
            stdout="",
            stderr=_truncate(logs),
            duration_ms=round((time.perf_counter() - start) * 1000, 2),
            error_type="container_error",
            error_message=f"[{label}] Container command failed.",
            error_classification="runtime",
        )

    except (DockerException, APIError) as exc:
        return SandboxExecutionResult(
            success=False,
            exit_code=98,
            stdout="",
            stderr=str(exc),
            duration_ms=round((time.perf_counter() - start) * 1000, 2),
            error_type="docker_error",
            error_message=f"[{label}] Docker execution failed: {exc}",
            error_classification="infrastructure",
        )

    finally:
        cleanup_start = time.perf_counter()
        cleanup_status = "success"
        cleanup_error: str | None = None

        if sandbox.cleanup_after_run and container is not None:
            try:
                container.remove(force=True)
            except Exception as exc:
                cleanup_status = "failed"
                cleanup_error = str(exc)
        if client is not None:
            try:
                client.close()
            except Exception as exc:
                cleanup_status = "failed"
                cleanup_error = cleanup_error or str(exc)

        logger.info(
            "Sandbox cleanup finished",
            extra={
                "request_id": request_id,
                "bug_id": bug_id,
                "stage": "sandbox_cleanup",
                "status": cleanup_status,
                "duration_ms": round((time.perf_counter() - cleanup_start) * 1000, 2),
                "data": {
                    "repo_full_name": repo_full_name,
                    "stack": label,
                    "cleanup_after_run": sandbox.cleanup_after_run,
                    "error_classification": "infrastructure" if cleanup_error else None,
                    "error_message": cleanup_error,
                },
            },
        )


def _run_plan_steps(
    job_container: Any,
    steps: list[tuple[str, str]],
    *,
    phase: str,
    timeout_seconds: int,
    emit: Callable[[dict[str, Any]], None],
    request_id: str,
    bug_id: str,
) -> SandboxExecutionResult:
    """
    Run the LLM's steps. With the patch, stop at the first failure. Without it ("before"),
    failures are expected, so keep going unless the step timed out.
    """
    start = time.perf_counter()
    log = ""
    first_failure: dict[str, Any] = {}
    emit({"message": f"llm_plan: running {len(steps)} evaluator-planned step(s)."})
    for index, (step_id, step_run) in enumerate(steps):
        emit({"message": f"llm_plan: step {step_id!r} start."})
        try:
            code, chunk = _exec_sh_in_container(
                job_container,
                f"set -e\nexport CI=1\n{step_run.strip()}",
                workdir="/workspace/repo",
                environment=_pytest_report_env(phase, index),
                timeout_seconds=timeout_seconds,
                emit=emit,
                scm_markers={},
                request_id=request_id,
                bug_id=bug_id,
                mirror_log_path=SANDBOX_CONSOLE_LOG_PATH,
            )
        except Exception as exc:
            return _result(
                success=False,
                exit_code=98,
                stdout=f"{log}\n=== step {step_id} ===\nexec error: {exc}\n",
                stderr="",
                start=start,
                error_type="evaluator_step_exec_failed",
                error_message=f"Plan step {step_id} exec failed.",
                failed_step_id=step_id,
            )
        log += f"\n{'=' * 40}\n=== step: {step_id} ===\n{chunk}"
        if code != 0:
            first_failure = first_failure or {
                "exit_code": code,
                "error_type": "test_command_failed",
                "error_message": f"Plan step {step_id} exited {code}.",
                "failed_step_id": step_id,
            }
            if phase == "after" or code == 97:
                break
    return _result(
        success=not first_failure,
        stdout=log,
        stderr="",
        start=start,
        **(first_failure or {"exit_code": 0}),
    )


def _run_stacks(
    job_container: Any,
    stacks: list[StackConfig],
    *,
    phase: str,
    repo_root: Path,
    merged_config: FileConfig,
    raw_yaml: dict | None,
    test_command: str,
    emit: Callable[[dict[str, Any]], None],
    request_id: str,
    bug_id: str,
    repo_full_name: str,
) -> SandboxExecutionResult:
    """Run each detected stack's test command (no LLM involved) and combine the results."""
    start = time.perf_counter()
    log = ""
    failing: dict[str, SandboxExecutionResult] = {}
    for index, stack in enumerate(stacks):
        label = _stack_label(stack)
        full_cmd, cmd_source = _resolve_stack_full_command(
            stack, merged_config, raw_yaml, test_command, None
        )
        emit({"message": f"commands: {label} ({cmd_source}) -> {full_cmd}"})
        emit({"message": f"tests: starting {label}."})
        r = _run_container_for_stack(
            stack,
            repo_root,
            merged_config,
            raw_yaml,
            test_command,
            None,
            request_id,
            bug_id,
            repo_full_name,
            job_container=job_container,
            emit_event=emit,
            exec_mirror_log_path=SANDBOX_CONSOLE_LOG_PATH,
            environment=_pytest_report_env(phase, index),
        )
        emit(
            {"message": f"tests: finished {label} (success={r.success}, exit_code={r.exit_code})."}
        )
        log += f"\n{'=' * 60}\n=== {label} ===\n{'=' * 60}\n{r.stdout}"
        if not r.success:
            failing[label] = r
            if r.exit_code == 97:  # timed out, so the container is gone
                break
    first = next(iter(failing.values()), None)
    return _result(
        success=first is None,
        exit_code=first.exit_code if first else 0,
        stdout=log,
        stderr="",
        start=start,
        error_type=first.error_type if first else None,
        error_message=f"Failed stacks: {', '.join(failing)}" if first else None,
    )


def _execute_sync(
    *,
    request_id: str,
    bug_id: str,
    repo_full_name: str,
    pr_number: int,
    patch_content: str,
    test_command: str,
    sandbox: SandboxConfig,
    clone_url: str,
    head_sha: str,
    github_token: str | None,
    emit_event: Callable[[dict[str, Any]], None] | None = None,
    llm_plan_steps: list[tuple[str, str]] | None = None,
) -> SandboxExecutionResult:
    start = time.perf_counter()
    patch_apply_start = 0.0

    try:
        import docker  # type: ignore
    except Exception as exc:  # pragma: no cover - environment dependency
        return _result(
            success=False,
            exit_code=90,
            stdout="",
            stderr="",
            start=start,
            error_type="docker_sdk_missing",
            error_message=f"Docker SDK unavailable: {exc}",
        )

    stdout = ""
    stderr = ""

    with tempfile.TemporaryDirectory(prefix=f"codesense-{request_id[:8]}-") as tmp:
        workdir = Path(tmp) / "repo"
        workdir.parent.mkdir(parents=True, exist_ok=True)
        repo_root = workdir / "repo"

        # Keep patch in a subdir so `git clone` can clone into /workspace/repo
        # while the patch file remains mounted and available for git apply.
        patch_dir = workdir / ".codesense_patch"
        patch_dir.mkdir(parents=True, exist_ok=True)
        patch_path = patch_dir / "codesense.patch"
        patch_path.write_text(patch_content, encoding="utf-8")
        # Tailed by PID1 in the job container; ``docker logs`` shows all mirrored exec output.
        (workdir / SANDBOX_CONSOLE_LOG_NAME).write_bytes(b"")

        docker_client = None
        try:
            docker_client = docker.from_env()
        except Exception as exc:
            return _result(
                success=False,
                exit_code=90,
                stdout="",
                stderr="",
                start=start,
                error_type="docker_sdk_missing",
                error_message=f"Could not initialize Docker client: {exc}",
            )

        try:
            emit = emit_event if emit_event else (lambda _payload: None)
    
            scm_markers: dict[str, str] = {
                "__CS_EVT__container_prep_clone_started": "sandbox_prepare: container started (clone+checkout).",
                "__CS_EVT__scm_clone_started": "scm: git clone started.",
                "__CS_EVT__scm_clone_completed": "scm: git clone completed.",
                "__CS_EVT__scm_checkout_started": "scm: git fetch + checkout started.",
                "__CS_EVT__scm_checkout_completed": "scm: git fetch + checkout completed.",
                "__CS_EVT__patch_check_started": "patch: git apply --check started.",
                "__CS_EVT__patch_check_completed": "patch: git apply --check completed.",
                "__CS_EVT__patch_apply_started": "patch: git apply started.",
                "__CS_EVT__patch_apply_completed": "patch: git apply completed.",
            }
    
            def _ensure_image(image: str) -> None:
                try:
                    docker_client.images.get(image)
                except Exception:
                    emit({"message": f"sandbox_prepare: pulling docker image {image}."})
                    docker_client.images.pull(image)
    
            image = sandbox.image
            _ensure_image(image)

            clone_env = {
                "CODESENSE_CLONE_URL": _auth_clone_url(clone_url, github_token),
                "CODESENSE_HEAD_SHA": head_sha,
            }

            clone_script = (
                _SH_ENSURE_GIT_PREFIX
                + _SH_CLONE_GIT_INSTALL_ELSE
                + _SH_ENSURE_GIT_SUFFIX
                + r"""
    echo "__CS_EVT__container_prep_clone_started"
    rm -rf /workspace/repo

    echo "__CS_EVT__scm_clone_started"
    git clone --depth 1 "$CODESENSE_CLONE_URL" /workspace/repo || exit 201
    echo "__CS_EVT__scm_clone_completed"

    echo "__CS_EVT__scm_checkout_started"
    git -C /workspace/repo fetch --depth 1 origin "$CODESENSE_HEAD_SHA" || exit 202
    git -C /workspace/repo checkout --detach "$CODESENSE_HEAD_SHA" || exit 203
    echo "__CS_EVT__scm_checkout_completed"
    """
            )

            patch_script = (
                _SH_ENSURE_GIT_PREFIX
                + _SH_PATCH_GIT_INSTALL_ELSE
                + _SH_ENSURE_GIT_SUFFIX
                + r"""
    # Keep an untouched copy, so the tests can also run without the patch.
    rm -rf /workspace/.codesense_original
    cp -a /workspace/repo /workspace/.codesense_original
    PATCH=/workspace/.codesense_patch/codesense.patch
    echo "__CS_EVT__patch_check_started"
    if git -C /workspace/repo apply --check "$PATCH" 2>/dev/null; then
      echo "__CS_EVT__patch_check_completed"
      echo "__CS_EVT__patch_apply_started"
      git -C /workspace/repo apply "$PATCH" || exit 206
    elif git -C /workspace/repo apply --check --ignore-whitespace "$PATCH" 2>/dev/null; then
      echo "__CS_EVT__patch_check_completed (--ignore-whitespace fallback)"
      echo "__CS_EVT__patch_apply_started"
      git -C /workspace/repo apply --ignore-whitespace "$PATCH" || exit 206
    else
      # Strip trailing whitespace from context/removal lines and retry.
      sed -e '/^ /s/[[:space:]]*$//' -e '/^-/s/[[:space:]]*$//' "$PATCH" > "${PATCH}.trimmed"
      if git -C /workspace/repo apply --check "${PATCH}.trimmed" 2>/dev/null; then
        echo "__CS_EVT__patch_check_completed (trailing-ws-trim fallback)"
        echo "__CS_EVT__patch_apply_started"
        git -C /workspace/repo apply "${PATCH}.trimmed" || exit 206
      elif git -C /workspace/repo apply --check --ignore-whitespace "${PATCH}.trimmed" 2>/dev/null; then
        echo "__CS_EVT__patch_check_completed (trailing-ws-trim + ignore-ws fallback)"
        echo "__CS_EVT__patch_apply_started"
        git -C /workspace/repo apply --ignore-whitespace "${PATCH}.trimmed" || exit 206
      else
        echo "__CS_EVT__patch_check_failed"
        git -C /workspace/repo apply --check "$PATCH"
        exit 205
      fi
    fi
    echo "__CS_EVT__patch_apply_completed"
    """
            )

            run_kw: dict[str, Any] = {
                "image": image,
                # PID1 tails the log file; each ``docker exec`` tees into it so ``docker logs`` works.
                "command": [
                    "sh",
                    "-c",
                    f"touch {SANDBOX_CONSOLE_LOG_PATH} && "
                    f"exec tail -n +1 -f {SANDBOX_CONSOLE_LOG_PATH}",
                ],
                "working_dir": "/workspace",
                "volumes": {str(workdir): {"bind": "/workspace", "mode": "rw"}},
                "detach": True,
                "stderr": True,
                "stdout": True,
                "mem_limit": f"{sandbox.memory_limit_mb}m",
                "nano_cpus": int(sandbox.cpu_limit * 1_000_000_000),
                "labels": sandbox_container_labels(request_id, "sandbox_job"),
            }
            if sandbox.network_enabled:
                run_kw["network_disabled"] = False
            else:
                run_kw["network_mode"] = "none"

            job_container = None
            try:
                emit(
                    {
                        "message": "sandbox_prepare: starting one sandbox container for clone, patch, and tests.",
                    }
                )
                job_container = docker_client.containers.run(**run_kw)
            except Exception as exc:
                return _result(
                    success=False,
                    exit_code=98,
                    stdout=stdout,
                    stderr=stderr,
                    start=start,
                    error_type="docker_error",
                    error_message=f"Could not start job sandbox container: {exc}",
                )

            try:
                emit(
                    {
                        "message": "sandbox_prepare: injecting patch into workspace (docker-safe).",
                    }
                )
                _put_codesense_patch_into_workspace(job_container, patch_content)
            except Exception as exc:
                return _result(
                    success=False,
                    exit_code=98,
                    stdout=stdout,
                    stderr=stderr,
                    start=start,
                    error_type="docker_error",
                    error_message=f"Could not copy patch into sandbox: {exc}",
                )

            emit(
                {"message": "sandbox_prepare: clone + checkout (exec in job container)."}
            )
            try:
                status_code, out_clone = _exec_sh_in_container(
                    job_container,
                    clone_script,
                    workdir="/workspace",
                    environment=clone_env,
                    timeout_seconds=int(sandbox.timeout_seconds),
                    emit=emit,
                    scm_markers=scm_markers,
                    request_id=request_id,
                    bug_id=bug_id,
                    mirror_log_path=SANDBOX_CONSOLE_LOG_PATH,
                )
            except Exception as exc:
                return _result(
                    success=False,
                    exit_code=98,
                    stdout=stdout,
                    stderr=stderr,
                    start=start,
                    error_type="docker_error",
                    error_message=f"Docker exec failed during clone: {exc}",
                )
            stdout += out_clone

            if status_code != 0:
                if status_code == 97:
                    return _result(
                        success=False,
                        exit_code=97,
                        stdout=stdout,
                        stderr=stderr,
                        start=start,
                        error_type="timeout",
                        error_message="Sandbox timed out during clone+checkout.",
                    )
                error_map = {
                    201: "git_clone_failed",
                    202: "git_fetch_failed",
                    203: "git_checkout_failed",
                    210: "infrastructure",
                }
                error_type = error_map.get(status_code, "infrastructure")
                return _result(
                    success=False,
                    exit_code=status_code,
                    stdout=stdout,
                    stderr=stderr,
                    start=start,
                    error_type=error_type,
                    error_message="Container clone+checkout failed.",
                )

            # ── YAML load (after clone, before patch) ───────────────────────
            emit({"message": "config: loading codesense.yaml (if present)."})
            base_for_merge = FileConfig(testing=file_config.testing, sandbox=sandbox)
            merged_codesense, raw_codesense = resolve_codesense_yaml_from_workdir(
                repo_root, base_for_merge
            )
            if raw_codesense is not None:
                emit({"message": "config: codesense.yaml loaded."})
            else:
                emit({"message": "config: codesense.yaml not found; using defaults."})

            emit({"message": "sandbox_prepare: applying patch (exec in job container)."})
            try:
                status_code2, out_patch = _exec_sh_in_container(
                    job_container,
                    patch_script,
                    workdir="/workspace",
                    environment=None,
                    timeout_seconds=int(sandbox.timeout_seconds),
                    emit=emit,
                    scm_markers=scm_markers,
                    request_id=request_id,
                    bug_id=bug_id,
                    mirror_log_path=SANDBOX_CONSOLE_LOG_PATH,
                )
            except Exception as exc:
                return _result(
                    success=False,
                    exit_code=98,
                    stdout=stdout,
                    stderr=stderr,
                    start=start,
                    error_type="docker_error",
                    error_message=f"Docker exec failed during patch: {exc}",
                )
            stdout += out_patch

            if status_code2 != 0:
                if status_code2 == 97:
                    return _result(
                        success=False,
                        exit_code=97,
                        stdout=stdout,
                        stderr=stderr,
                        start=start,
                        error_type="timeout",
                        error_message="Sandbox timed out during patch apply.",
                    )
                error_map2 = {
                    205: "patch_check_failed",
                    206: "patch_apply_failed",
                    210: "infrastructure",
                }
                error_type2 = error_map2.get(status_code2, "patch_apply_failed")
                return _result(
                    success=False,
                    exit_code=status_code2,
                    stdout=stdout,
                    stderr=stderr,
                    start=start,
                    error_type=error_type2,
                    error_message="Container patch apply failed.",
                )

            emit({"message": "patch: patch apply completed (repo is patched)."})

            changed_files: list[ChangedFile] | None = None
            try:
                changed_files = _capture_changed_files(job_container)
            except Exception as exc:
                # Tests can still run, but without this record no PR will be opened.
                logger.warning(
                    "Could not record patched files",
                    extra={"request_id": request_id, "bug_id": bug_id, "error": str(exc)},
                )
                emit({"message": f"patch: could not record patched files: {exc}"})

            stacks: list[StackConfig] = []
            if not llm_plan_steps:
                stacks = detect_all_stacks(repo_root)
                if not stacks:
                    return _result(
                        success=False,
                        exit_code=99,
                        stdout=stdout,
                        stderr=stderr,
                        start=start,
                        error_type="unknown_stack",
                        error_message="Could not detect tech stack after patch apply.",
                    )
                emit(
                    {
                        "message": f"stacks: detected {len(stacks)} stack(s): "
                        + ", ".join(_stack_label(s) for s in stacks),
                    }
                )

            def run_tests(phase: str) -> SandboxExecutionResult:
                """Run every command on whatever is at /workspace/repo now."""
                if llm_plan_steps:
                    return _run_plan_steps(
                        job_container,
                        llm_plan_steps,
                        phase=phase,
                        timeout_seconds=int(sandbox.timeout_seconds),
                        emit=emit,
                        request_id=request_id,
                        bug_id=bug_id,
                    )
                return _run_stacks(
                    job_container,
                    stacks,
                    phase=phase,
                    repo_root=repo_root,
                    merged_config=merged_codesense,
                    raw_yaml=raw_codesense,
                    test_command=test_command,
                    emit=emit,
                    request_id=request_id,
                    bug_id=bug_id,
                    repo_full_name=repo_full_name,
                )

            command_count = len(llm_plan_steps or stacks)
            try:
                repo_files = _paths(
                    _container_sh(
                        job_container,
                        "git ls-tree -r --name-only -z HEAD",
                        workdir="/workspace/repo",
                    )
                )

                emit({"message": "tests: first run, without the patch."})
                _container_sh(
                    job_container, f"mv repo {_PATCHED_COPY} && mv {_ORIGINAL_COPY} repo"
                )
                before_run = run_tests("before")
                # A timeout kills the container. Start it again: the files are still there.
                job_container.start()
                before = _read_reports(job_container, "before", command_count)

                emit({"message": "tests: second run, with the patch."})
                _container_sh(
                    job_container,
                    f"rm -rf repo {_REPORT_DIR}/after && mv {_PATCHED_COPY} repo",
                )
            except Exception as exc:
                return _result(
                    success=False,
                    exit_code=98,
                    stdout=stdout,
                    stderr=stderr,
                    start=start,
                    error_type="docker_error",
                    error_message=f"Could not run the tests without the patch: {exc}",
                )

            after_run = run_tests("after")
            # Keep the second run last: the coder's feedback is taken from the end of the log.
            stdout += (
                f"\n{'#' * 60}\n### Tests WITHOUT the patch (exit {before_run.exit_code}; "
                f"failures here are expected)\n{'#' * 60}\n"
                f"{before_run.stdout[-_MAX_BEFORE_LOG_CHARS:]}\n"
                f"\n{'#' * 60}\n### Tests WITH the patch\n{'#' * 60}\n{after_run.stdout}"
            )
            if not after_run.success:
                return _result(
                    success=False,
                    exit_code=after_run.exit_code,
                    stdout=stdout,
                    stderr=stderr,
                    start=start,
                    error_type=after_run.error_type,
                    error_message=after_run.error_message,
                    failed_step_id=after_run.failed_step_id,
                    changed_files=changed_files,
                )

            after = _read_reports(job_container, "after", command_count)
            try:
                modified_files = _paths(
                    _container_sh(
                        job_container,
                        "git diff --name-only --no-renames -z HEAD",
                        workdir="/workspace/repo",
                    )
                )
            except Exception as exc:
                logger.warning("Could not list modified files", extra={"error": str(exc)})
                modified_files = repo_files  # trust none of the tests
            verdict = judge(
                before,
                after,
                patched_files=None if changed_files is None else [f.path for f in changed_files],
                repo_files=repo_files,
                modified_files=modified_files,
            )
            emit({"message": f"verdict: {verdict.status}. {verdict.reason or ''}".strip()})
            failed = verdict.status == "FAIL"
            return _result(
                success=not failed,
                exit_code=1 if failed else 0,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="tests_got_worse" if failed else None,
                error_message=verdict.reason if failed else None,
                changed_files=changed_files,
                fixed_tests=verdict.fixed_tests,
                unverified_reason=verdict.reason if verdict.status == "UNVERIFIED" else None,
            )

        finally:
            if docker_client is not None:
                try:
                    docker_client.close()
                except Exception:
                    pass

        # End of sandbox execution.


async def execute_patch_in_sandbox(
    *,
    request_id: str,
    bug_id: str,
    repo_full_name: str,
    pr_number: int,
    patch_content: str,
    test_command: str,
    sandbox: SandboxConfig,
    github_token: str | None,
    llm_plan_steps: list[tuple[str, str]] | None = None,
) -> SandboxExecutionResult:
    # Stream fine-grained evaluator timeline via SSE by bridging sync docker
    # work (runs in a worker thread) -> async SSE emitter.
    stream_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    async def _pump_events() -> None:
        while True:
            item = await stream_queue.get()
            if item is None:
                return
            await record_event(
                request_id,
                "evaluator",
                "thinking",
                data=item,
            )

    emit_event: Callable[[dict[str, Any]], None] = (
        lambda payload: loop.call_soon_threadsafe(
            stream_queue.put_nowait, payload
        )
    )

    pump_task = asyncio.create_task(_pump_events())
    prepare_start = time.perf_counter()

    try:
        logger.info(
            "Sandbox execution requested",
            extra={
                "request_id": request_id,
                "bug_id": bug_id,
                "stage": "sandbox_prepare",
                "status": "running",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "image": sandbox.image,
                    "network_enabled": sandbox.network_enabled,
                    "timeout_seconds": sandbox.timeout_seconds,
                },
            },
        )

        emit_event({"message": "sandbox_prepare: resolving PR checkout metadata."})

        checkout = await fetch_pr_checkout(
            repo_full_name=repo_full_name,
            pr_number=pr_number,
            token=github_token,
        )
        if not checkout.found or not checkout.clone_url or not checkout.head_sha:
            failure_result = SandboxExecutionResult(
                success=False,
                exit_code=91,
                stdout="",
                stderr="",
                duration_ms=0.0,
                error_type=checkout.error_type or "checkout_failed",
                error_message=checkout.error_message
                or "Unable to fetch PR checkout metadata.",
                error_classification=_classify_error(
                    checkout.error_type or "checkout_failed"
                ),
            )

            logger.warning(
                "Sandbox prepare failed",
                extra={
                    "request_id": request_id,
                    "bug_id": bug_id,
                    "stage": "sandbox_prepare",
                    "status": "failed",
                    "duration_ms": round(
                        (time.perf_counter() - prepare_start) * 1000, 2
                    ),
                    "data": {
                        "repo_full_name": repo_full_name,
                        "pr_number": pr_number,
                        "error_type": failure_result.error_type,
                        "error_classification": failure_result.error_classification,
                        "error_message": failure_result.error_message,
                    },
                },
            )
            return failure_result

        emit_event(
            {
                "message": f"sandbox_prepare: cloning PR head (sha={checkout.head_sha[:7]})."
            }
        )

        logger.info(
            "Sandbox prepare completed",
            extra={
                "request_id": request_id,
                "bug_id": bug_id,
                "stage": "sandbox_prepare",
                "status": "ready",
                "duration_ms": round((time.perf_counter() - prepare_start) * 1000, 2),
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "head_sha": checkout.head_sha,
                },
            },
        )

        result = await asyncio.to_thread(
            _execute_sync,
            request_id=request_id,
            bug_id=bug_id,
            repo_full_name=repo_full_name,
            pr_number=pr_number,
            patch_content=patch_content,
            test_command=test_command,
            sandbox=sandbox,
            clone_url=checkout.clone_url,
            head_sha=checkout.head_sha,
            github_token=github_token,
            emit_event=emit_event,
            llm_plan_steps=llm_plan_steps,
        )
        result.head_sha = checkout.head_sha
        result.head_ref = checkout.head_ref
        result.head_repo_full_name = checkout.head_repo_full_name

        logger.info(
            "Sandbox execution finished",
            extra={
                "request_id": request_id,
                "bug_id": bug_id,
                "stage": "sandbox_test_run",
                "status": "success" if result.success else "failed",
                "duration_ms": result.duration_ms,
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "exit_code": result.exit_code,
                    "error_type": result.error_type,
                    "error_classification": result.error_classification,
                    "error_message": result.error_message,
                },
            },
        )

        return result
    finally:
        # Stop SSE pump.
        loop.call_soon_threadsafe(stream_queue.put_nowait, None)
        await pump_task
