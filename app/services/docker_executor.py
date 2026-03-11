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


def _execute_sync(
    *,
    request_id: str,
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

    try:
        import docker  # type: ignore
        from docker.errors import APIError, ContainerError, DockerException, ImageNotFound  # type: ignore
    except Exception as exc:  # pragma: no cover - environment dependency
        return SandboxExecutionResult(
            success=False,
            exit_code=90,
            stdout="",
            stderr="",
            duration_ms=round((time.perf_counter() - start) * 1000, 2),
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
        rc, out, err = _run_cmd(
            ["git", "clone", "--depth", "1", clone_url, str(workdir)],
            cwd=Path(tmp),
            timeout_seconds=sandbox.timeout_seconds,
        )
        stdout += out
        stderr += err
        if rc != 0:
            return SandboxExecutionResult(
                success=False,
                exit_code=92,
                stdout=_truncate(stdout),
                stderr=_truncate(stderr),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error_type="git_clone_failed",
                error_message="Failed to clone repository for sandbox evaluation.",
            )

        rc, out, err = _run_cmd(
            ["git", "fetch", "--depth", "1", "origin", head_sha],
            cwd=workdir,
            timeout_seconds=sandbox.timeout_seconds,
        )
        stdout += out
        stderr += err
        if rc != 0:
            return SandboxExecutionResult(
                success=False,
                exit_code=93,
                stdout=_truncate(stdout),
                stderr=_truncate(stderr),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error_type="git_fetch_failed",
                error_message="Failed to fetch PR head SHA.",
            )

        rc, out, err = _run_cmd(
            ["git", "checkout", "--detach", head_sha],
            cwd=workdir,
            timeout_seconds=sandbox.timeout_seconds,
        )
        stdout += out
        stderr += err
        if rc != 0:
            return SandboxExecutionResult(
                success=False,
                exit_code=94,
                stdout=_truncate(stdout),
                stderr=_truncate(stderr),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error_type="git_checkout_failed",
                error_message="Failed to checkout PR head SHA.",
            )

        patch_path = workdir / "codesense.patch"
        patch_path.write_text(patch_content, encoding="utf-8")

        rc, out, err = _run_cmd(
            ["git", "apply", "--check", str(patch_path)],
            cwd=workdir,
            timeout_seconds=sandbox.timeout_seconds,
        )
        stdout += out
        stderr += err
        if rc != 0:
            return SandboxExecutionResult(
                success=False,
                exit_code=95,
                stdout=_truncate(stdout),
                stderr=_truncate(stderr),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error_type="patch_check_failed",
                error_message="Patch failed git apply --check.",
            )

        rc, out, err = _run_cmd(
            ["git", "apply", str(patch_path)],
            cwd=workdir,
            timeout_seconds=sandbox.timeout_seconds,
        )
        stdout += out
        stderr += err
        if rc != 0:
            return SandboxExecutionResult(
                success=False,
                exit_code=96,
                stdout=_truncate(stdout),
                stderr=_truncate(stderr),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error_type="patch_apply_failed",
                error_message="Patch failed to apply.",
            )

        setup = sandbox.setup_command.strip() if sandbox.setup_command else ""
        runner = test_command
        full_cmd = f"{setup} && {runner}" if setup else runner

        try:
            client = docker.from_env()
            try:
                client.images.get(sandbox.image)
            except ImageNotFound:
                logger.info(
                    "Sandbox image missing locally; pulling",
                    extra={
                        "stage": "sandbox_prepare",
                        "status": "running",
                        "data": {
                            "request_id": request_id,
                            "repo_full_name": repo_full_name,
                            "image": sandbox.image,
                        },
                    },
                )
                client.images.pull(sandbox.image)

            container = client.containers.run(
                image=sandbox.image,
                command=["sh", "-lc", full_cmd],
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

            return SandboxExecutionResult(
                success=status_code == 0,
                exit_code=status_code,
                stdout=_truncate(stdout),
                stderr=_truncate(stderr),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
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
            return SandboxExecutionResult(
                success=False,
                exit_code=int(exc.exit_status),
                stdout=_truncate(stdout),
                stderr=_truncate(stderr),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error_type="container_error",
                error_message="Container command failed.",
            )
        except subprocess.TimeoutExpired:
            return SandboxExecutionResult(
                success=False,
                exit_code=97,
                stdout=_truncate(stdout),
                stderr=_truncate(stderr),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error_type="timeout",
                error_message="Sandbox execution timed out.",
            )
        except (DockerException, APIError) as exc:
            return SandboxExecutionResult(
                success=False,
                exit_code=98,
                stdout=_truncate(stdout),
                stderr=_truncate(stderr),
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error_type="docker_error",
                error_message=f"Docker execution failed: {exc}",
            )
        finally:
            if sandbox.cleanup_after_run and container is not None:
                try:
                    container.remove(force=True)
                except Exception:
                    pass
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass


async def execute_patch_in_sandbox(
    *,
    request_id: str,
    repo_full_name: str,
    pr_number: int,
    patch_content: str,
    test_command: str,
    sandbox: SandboxConfig,
    github_token: str | None,
) -> SandboxExecutionResult:
    logger.info(
        "Sandbox execution requested",
        extra={
            "request_id": request_id,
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
        return SandboxExecutionResult(
            success=False,
            exit_code=91,
            stdout="",
            stderr="",
            duration_ms=0.0,
            error_type=checkout.error_type or "checkout_failed",
            error_message=checkout.error_message
            or "Unable to fetch PR checkout metadata.",
        )

    result = await asyncio.to_thread(
        _execute_sync,
        request_id=request_id,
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
            "stage": "sandbox_test_run",
            "status": "success" if result.success else "failed",
            "duration_ms": result.duration_ms,
            "data": {
                "repo_full_name": repo_full_name,
                "pr_number": pr_number,
                "exit_code": result.exit_code,
                "error_type": result.error_type,
                "error_message": result.error_message,
            },
        },
    )

    return result
