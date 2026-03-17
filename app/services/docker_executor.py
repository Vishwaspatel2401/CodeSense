from __future__ import annotations

import asyncio
import logging
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from app.config import SandboxConfig
from app.integrations.github_api import fetch_pr_checkout
from app.services.stack_detector import detect_stack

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


def _truncate(text: str, *, limit: int = 12000) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 15] + "\n...<truncated>"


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
    cleanup_start = 0.0

    try:
        import docker  # type: ignore
        from docker.errors import APIError, ContainerError, DockerException, ImageNotFound  # type: ignore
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

    client = None
    container = None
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

        # Detect tech stack from cloned repo files
        detected = detect_stack(workdir)
        if detected is None:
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
            "Stack detected",
            extra={
                "request_id": request_id,
                "bug_id": bug_id,
                "stage": "sandbox_prepare",
                "status": "stack_detected",
                "data": {
                    "repo_full_name": repo_full_name,
                    "language": detected.language,
                    "image": detected.image,
                    "test_command": detected.test_command,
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

        # Use detected stack image/setup instead of fixed sandbox config
        effective_image = detected.image
        effective_setup = detected.setup_command.strip() if detected.setup_command else ""
        effective_test = detected.test_command
        full_cmd = f"{effective_setup} && {effective_test}" if effective_setup else effective_test

        try:
            client = docker.from_env()
            try:
                client.images.get(effective_image)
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
                            "image": effective_image,
                        },
                    },
                )
                client.images.pull(effective_image)

            container = client.containers.run(
                image=effective_image,
                command=["sh", "-c", full_cmd],
                working_dir="/workspace",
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
            stdout += logs

            return _result(
                success=status_code == 0,
                exit_code=status_code,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type=None if status_code == 0 else "test_command_failed",
                error_message=None if status_code == 0 else "Sandbox test command exited non-zero.",
            )
        except ContainerError as exc:
            raw_stderr = exc.stderr
            if isinstance(raw_stderr, bytes):
                logs = raw_stderr.decode("utf-8", errors="replace")
            elif isinstance(raw_stderr, str):
                logs = raw_stderr
            else:
                logs = ""
            stderr += logs
            return _result(
                success=False,
                exit_code=int(exc.exit_status),
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="container_error",
                error_message="Container command failed.",
            )
        except subprocess.TimeoutExpired:
            return _result(
                success=False,
                exit_code=97,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="timeout",
                error_message="Sandbox execution timed out.",
            )
        except (DockerException, APIError) as exc:
            return _result(
                success=False,
                exit_code=98,
                stdout=stdout,
                stderr=stderr,
                start=start,
                error_type="docker_error",
                error_message=f"Docker execution failed: {exc}",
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
                        "pr_number": pr_number,
                        "cleanup_after_run": sandbox.cleanup_after_run,
                        "error_classification": "infrastructure" if cleanup_error else None,
                        "error_message": cleanup_error,
                    },
                },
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
