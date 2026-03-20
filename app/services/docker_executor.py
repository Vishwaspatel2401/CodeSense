from __future__ import annotations

"""
Evaluation uses the **local Docker daemon** (``docker.from_env()``) on the machine that runs the
FastAPI app. Git clone/fetch/checkout happen in a **host temp directory** first; containers then
bind-mount that directory to ``/workspace``. Docker Desktop (or Linux dockerd) must be running
when you start ``uvicorn`` locally.

After clone + patch, YAML from the repo (``codesense.yaml``, ``docker-compose*.yml``, etc.) can be
sent to the LLM to infer per-stack test commands when ``OPENROUTER_API_KEY`` is set. Otherwise:
patch override → repo ``codesense.yaml`` → stack detection.
"""

import asyncio
import json
import logging
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import (
    FileConfig,
    SandboxConfig,
    explicit_sandbox_image_in_raw,
    explicit_testing_command_in_raw,
    file_config,
    resolve_codesense_yaml_from_workdir,
    settings,
)
from app.integrations.github_api import fetch_pr_checkout
from app.services.stack_detector import StackConfig, detect_all_stacks

logger = logging.getLogger("codesense.docker_executor")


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
    runtime_errors = {"container_error", "test_command_failed"}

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
    )


def _stack_label(stack: StackConfig) -> str:
    return f"{stack.language}{'/' + stack.subdir if stack.subdir else ''}"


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
                '{"stacks":[{"language":"python","subdir":null,"test_command":"pytest -q"}]}'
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
) -> SandboxExecutionResult:
    """
    Spin up one Docker container for a single detected stack and return its
    SandboxExecutionResult.  Thread-safe — uses only local variables.
    Cleanup (remove container, close client) is handled before returning.
    """
    import docker  # type: ignore
    from docker.errors import APIError, ContainerError, DockerException, ImageNotFound  # type: ignore

    sandbox = merged_config.sandbox
    label = _stack_label(detected)
    effective_workdir = (
        f"/workspace/{detected.subdir}" if detected.subdir else "/workspace"
    )

    image = (
        merged_config.sandbox.image
        if explicit_sandbox_image_in_raw(raw_yaml)
        else detected.image
    )

    effective_setup = (
        merged_config.sandbox.setup_command
        if merged_config.sandbox.setup_command is not None
        else (detected.setup_command or "")
    ).strip()
    pt = (patch_test_command or "").strip()
    if pt and pt.lower() != "auto":
        chosen_test = pt
    elif llm_test_command:
        chosen_test = llm_test_command.strip()
    elif explicit_testing_command_in_raw(raw_yaml):
        chosen_test = merged_config.testing.command.strip()
    else:
        chosen_test = detected.test_command

    full_cmd = (
        f"{effective_setup} && {chosen_test}"
        if effective_setup
        else chosen_test
    )

    container = None
    client = None
    start = time.perf_counter()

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

        clone_url = _auth_clone_url(clone_url, github_token)
        try:
            rc, out, err = _run_cmd(
                ["git", "clone", "--depth", "1", clone_url, str(workdir)],
                cwd=Path(tmp),
                timeout_seconds=sandbox.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return _result(
                success=False,
                exit_code=97,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="timeout",
                error_message="Sandbox execution timed out during git clone.",
            )
        stdout += out
        stderr += err
        if rc != 0:
            return _result(
                success=False,
                exit_code=92,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="git_clone_failed",
                error_message="Failed to clone repository for sandbox evaluation.",
            )

        try:
            rc, out, err = _run_cmd(
                ["git", "fetch", "--depth", "1", "origin", head_sha],
                cwd=workdir,
                timeout_seconds=sandbox.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return _result(
                success=False,
                exit_code=97,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="timeout",
                error_message="Sandbox execution timed out during git fetch.",
            )
        stdout += out
        stderr += err
        if rc != 0:
            return _result(
                success=False,
                exit_code=93,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="git_fetch_failed",
                error_message="Failed to fetch PR head SHA.",
            )

        try:
            rc, out, err = _run_cmd(
                ["git", "checkout", "--detach", head_sha],
                cwd=workdir,
                timeout_seconds=sandbox.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return _result(
                success=False,
                exit_code=97,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="timeout",
                error_message="Sandbox execution timed out during git checkout.",
            )
        stdout += out
        stderr += err
        if rc != 0:
            return _result(
                success=False,
                exit_code=94,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="git_checkout_failed",
                error_message="Failed to checkout PR head SHA.",
            )

        # ── Stack detection ───────────────────────────────────────────────────
        stacks = detect_all_stacks(workdir)
        if not stacks:
            return _result(
                success=False,
                exit_code=99,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="unknown_stack",
                error_message=(
                    "Could not detect tech stack. "
                    "No requirements.txt, setup.py, pyproject.toml, package.json, "
                    "pom.xml, build.gradle, or go.mod found in repository."
                ),
            )

        logger.info(
            "Stacks detected",
            extra={
                "request_id": request_id,
                "bug_id": bug_id,
                "stage": "sandbox_prepare",
                "status": "stacks_detected",
                "data": {
                    "repo_full_name": repo_full_name,
                    "count": len(stacks),
                    "languages": [s.language for s in stacks],
                    "subdirs": [s.subdir or "root" for s in stacks],
                },
            },
        )

        patch_path = workdir / "codesense.patch"
        patch_path.write_text(patch_content, encoding="utf-8")

        patch_apply_start = time.perf_counter()
        try:
            rc, out, err = _run_cmd(
                ["git", "apply", "--check", str(patch_path)],
                cwd=workdir,
                timeout_seconds=sandbox.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            logger.warning(
                "Sandbox patch apply failed",
                extra={
                    "request_id": request_id,
                    "bug_id": bug_id,
                    "stage": "sandbox_patch_apply",
                    "status": "failed",
                    "duration_ms": round((time.perf_counter() - patch_apply_start) * 1000, 2),
                    "data": {
                        "repo_full_name": repo_full_name,
                        "pr_number": pr_number,
                        "error_type": "timeout",
                        "error_classification": "timeout",
                    },
                },
            )
            return _result(
                success=False,
                exit_code=97,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="timeout",
                error_message="Sandbox execution timed out during patch check.",
            )
        stdout += out
        stderr += err
        if rc != 0:
            logger.warning(
                "Sandbox patch apply failed",
                extra={
                    "request_id": request_id,
                    "bug_id": bug_id,
                    "stage": "sandbox_patch_apply",
                    "status": "failed",
                    "duration_ms": round((time.perf_counter() - patch_apply_start) * 1000, 2),
                    "data": {
                        "repo_full_name": repo_full_name,
                        "pr_number": pr_number,
                        "error_type": "patch_check_failed",
                        "error_classification": "patch",
                    },
                },
            )
            return _result(
                success=False,
                exit_code=95,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="patch_check_failed",
                error_message="Patch failed git apply --check.",
            )

        try:
            rc, out, err = _run_cmd(
                ["git", "apply", str(patch_path)],
                cwd=workdir,
                timeout_seconds=sandbox.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            logger.warning(
                "Sandbox patch apply failed",
                extra={
                    "request_id": request_id,
                    "bug_id": bug_id,
                    "stage": "sandbox_patch_apply",
                    "status": "failed",
                    "duration_ms": round((time.perf_counter() - patch_apply_start) * 1000, 2),
                    "data": {
                        "repo_full_name": repo_full_name,
                        "pr_number": pr_number,
                        "error_type": "timeout",
                        "error_classification": "timeout",
                    },
                },
            )
            return _result(
                success=False,
                exit_code=97,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="timeout",
                error_message="Sandbox execution timed out during patch apply.",
            )
        stdout += out
        stderr += err
        if rc != 0:
            logger.warning(
                "Sandbox patch apply failed",
                extra={
                    "request_id": request_id,
                    "bug_id": bug_id,
                    "stage": "sandbox_patch_apply",
                    "status": "failed",
                    "duration_ms": round((time.perf_counter() - patch_apply_start) * 1000, 2),
                    "data": {
                        "repo_full_name": repo_full_name,
                        "pr_number": pr_number,
                        "error_type": "patch_apply_failed",
                        "error_classification": "patch",
                    },
                },
            )
            return _result(
                success=False,
                exit_code=96,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="patch_apply_failed",
                error_message="Patch failed to apply.",
            )

        logger.info(
            "Sandbox patch applied",
            extra={
                "request_id": request_id,
                "bug_id": bug_id,
                "stage": "sandbox_patch_apply",
                "status": "success",
                "duration_ms": round((time.perf_counter() - patch_apply_start) * 1000, 2),
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                },
            },
        )

        # Per-repo codesense.yaml merged onto evaluator defaults (global file_config.testing +
        # sandbox settings passed into this run).
        base_for_merge = FileConfig(testing=file_config.testing, sandbox=sandbox)
        merged_codesense, raw_codesense = resolve_codesense_yaml_from_workdir(
            workdir, base_for_merge
        )

        llm_cmds = _llm_infer_test_commands_from_yaml(
            workdir=workdir,
            stacks=stacks,
            request_id=request_id,
            bug_id=bug_id,
        )

        # ── Run one container per stack, in parallel ──────────────────────────
        from concurrent.futures import ThreadPoolExecutor, as_completed

        with ThreadPoolExecutor(max_workers=len(stacks)) as pool:
            future_to_stack = {
                pool.submit(
                    _run_container_for_stack,
                    stack,
                    workdir,
                    merged_codesense,
                    raw_codesense,
                    test_command,
                    llm_cmds.get(_stack_label(stack)) if llm_cmds else None,
                    request_id,
                    bug_id,
                    repo_full_name,
                ): stack
                for stack in stacks
            }
            per_stack_results: dict[str, SandboxExecutionResult] = {}
            for future in as_completed(future_to_stack):
                stack = future_to_stack[future]
                label = f"{stack.language}{'/' + stack.subdir if stack.subdir else ''}"
                per_stack_results[label] = future.result()

        # ── Aggregate ─────────────────────────────────────────────────────────
        overall_success = all(r.success for r in per_stack_results.values())

        combined_stdout = stdout  # include git clone / patch output
        for label, r in per_stack_results.items():
            combined_stdout += (
                f"\n{'=' * 60}\n=== {label} ===\n{'=' * 60}\n{r.stdout}"
            )

        failing = {lbl: r for lbl, r in per_stack_results.items() if not r.success}
        first_fail = next(iter(failing.values()), None)

        return _result(
            success=overall_success,
            exit_code=0 if overall_success else (first_fail.exit_code if first_fail else -1),
            stdout=combined_stdout,
            stderr=stderr,
            start=start,
            error_type=(
                None if overall_success
                else (first_fail.error_type if first_fail else "test_command_failed")
            ),
            error_message=(
                None if overall_success
                else f"Failed stacks: {', '.join(failing.keys())}"
            ),
        )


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
) -> SandboxExecutionResult:
    prepare_start = time.perf_counter()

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
            error_classification=_classify_error(checkout.error_type or "checkout_failed"),
        )

        logger.warning(
            "Sandbox prepare failed",
            extra={
                "request_id": request_id,
                "bug_id": bug_id,
                "stage": "sandbox_prepare",
                "status": "failed",
                "duration_ms": round((time.perf_counter() - prepare_start) * 1000, 2),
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
    )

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
