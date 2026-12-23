from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass
from urllib import error, parse, request

from app.graph.state import ChangedFile


logger = logging.getLogger("codesense.github_api")


async def get_installation_token(installation_id: int) -> str | None:
    """
    Exchange a GitHub App installation ID for a temporary access token.
    Signs a JWT with the App private key, then calls
    POST /app/installations/{id}/access_tokens.
    Returns the token string, or None if App credentials not configured.
    """
    from app.config import settings

    if not settings.github_app_id or not settings.github_app_private_key:
        return None

    try:
        import jwt
    except ImportError:
        logger.error("PyJWT not installed — cannot generate GitHub App token")
        return None

    now = int(time.time())
    payload = {"iat": now - 60, "exp": now + 600, "iss": settings.github_app_id}
    app_jwt = jwt.encode(payload, settings.github_app_private_key, algorithm="RS256")

    def _exchange() -> str | None:
        req = request.Request(
            f"https://api.github.com/app/installations/{installation_id}/access_tokens",
            method="POST",
            headers={
                "Authorization": f"Bearer {app_jwt}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "codesense-poc",
            },
        )
        with request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("token")

    try:
        token = await asyncio.to_thread(_exchange)
        logger.info(
            "GitHub App installation token obtained",
            extra={
                "stage": "github_app_token",
                "status": "ok",
                "data": {"installation_id": installation_id},
            },
        )
        return token
    except Exception as exc:
        logger.warning(
            "GitHub App installation token exchange failed",
            extra={
                "stage": "github_app_token",
                "status": "failed",
                "data": {"installation_id": installation_id, "error": str(exc)},
            },
        )
        return None


async def resolve_token(installation_id: int | None) -> str | None:
    """
    Returns the best available GitHub token:
    1. If installation_id provided + App credentials configured → installation token
    2. Otherwise → fall back to PAT from settings.github_token
    """
    if installation_id is not None:
        token = await get_installation_token(installation_id)
        if token:
            return token
    from app.config import settings
    return settings.github_token.get_secret_value() if settings.github_token else None


@dataclass(slots=True)
class GitHubPRFilesFetchResult:
    files: list[str]
    error_type: str | None = None
    error_message: str | None = None
    http_status: int | None = None
    # Concatenated per-file ``patch`` strings from GET /pulls/{n}/files (base→head).
    unified_diff_excerpt: str = ""


@dataclass(slots=True)
class GitHubCommentPostResult:
    posted: bool
    error_type: str | None = None
    error_message: str | None = None
    http_status: int | None = None
    html_url: str | None = None


@dataclass(slots=True)
class GitHubPRHeadResult:
    found: bool
    head_ref: str | None = None
    head_sha: str | None = None
    base_ref: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    http_status: int | None = None


@dataclass(slots=True)
class GitHubPRCheckoutResult:
    found: bool
    head_sha: str | None = None
    head_ref: str | None = None
    base_ref: str | None = None
    clone_url: str | None = None
    head_repo_full_name: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    http_status: int | None = None


@dataclass(slots=True)
class GitHubCommitCreateResult:
    created: bool
    commit_sha: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    http_status: int | None = None


@dataclass(slots=True)
class GitHubBranchCreateResult:
    created: bool
    branch_name: str
    error_type: str | None = None
    error_message: str | None = None
    http_status: int | None = None


@dataclass(slots=True)
class GitHubDraftPRCreateResult:
    created: bool
    already_exists: bool = False
    number: int | None = None
    html_url: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    http_status: int | None = None


def _fetch_pr_changed_files_sync(
    *, repo_full_name: str, pr_number: int, token: str
) -> GitHubPRFilesFetchResult:
    if not token:
        return GitHubPRFilesFetchResult(
            files=[],
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )

    if "/" not in repo_full_name or pr_number <= 0:
        return GitHubPRFilesFetchResult(
            files=[],
            error_type="invalid_input",
            error_message="Invalid repo_full_name or pr_number.",
        )

    url = f"https://api.github.com/repos/{repo_full_name}/pulls/{pr_number}/files?per_page=100"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "codesense-poc",
    }

    req = request.Request(url=url, headers=headers, method="GET")
    try:
        with request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        status = int(exc.code)
        if status == 401:
            return GitHubPRFilesFetchResult(
                files=[],
                error_type="auth_failed",
                error_message="GitHub API returned 401 Unauthorized.",
                http_status=status,
            )
        if status == 403:
            return GitHubPRFilesFetchResult(
                files=[],
                error_type="access_denied_or_rate_limited",
                error_message="GitHub API returned 403 Forbidden (permission or rate limit).",
                http_status=status,
            )
        if status == 404:
            return GitHubPRFilesFetchResult(
                files=[],
                error_type="repo_or_pr_not_found",
                error_message="GitHub API returned 404 Not Found for repo or PR.",
                http_status=status,
            )
        return GitHubPRFilesFetchResult(
            files=[],
            error_type="http_error",
            error_message=f"GitHub API returned HTTP {status}.",
            http_status=status,
        )
    except TimeoutError:
        return GitHubPRFilesFetchResult(
            files=[],
            error_type="network_timeout",
            error_message="Timed out calling GitHub API.",
        )
    except error.URLError as exc:
        return GitHubPRFilesFetchResult(
            files=[],
            error_type="network_error",
            error_message=f"Network error calling GitHub API: {exc.reason}",
        )
    except json.JSONDecodeError:
        return GitHubPRFilesFetchResult(
            files=[],
            error_type="invalid_json",
            error_message="GitHub API response was not valid JSON.",
        )

    if not isinstance(payload, list):
        return GitHubPRFilesFetchResult(
            files=[],
            error_type="unexpected_payload",
            error_message="GitHub API returned a non-list payload for PR files endpoint.",
        )

    files: list[str] = []
    patch_chunks: list[str] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        filename = item.get("filename")
        if isinstance(filename, str) and filename:
            files.append(filename)
            raw_patch = item.get("patch")
            if isinstance(raw_patch, str) and raw_patch.strip():
                patch_chunks.append(f"### {filename} ###\n{raw_patch}")

    excerpt = "\n\n".join(patch_chunks)
    return GitHubPRFilesFetchResult(files=files, unified_diff_excerpt=excerpt)


async def fetch_pr_changed_files(
    *, repo_full_name: str, pr_number: int, token: str | None
) -> GitHubPRFilesFetchResult:
    if not token:
        result = GitHubPRFilesFetchResult(
            files=[],
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
        logger.warning(
            "GitHub PR files fetch failed",
            extra={
                "stage": "github_api_fetch",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )
        return result

    result = await asyncio.to_thread(
        _fetch_pr_changed_files_sync,
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        token=token,
    )

    if result.error_type:
        logger.warning(
            "GitHub PR files fetch failed",
            extra={
                "stage": "github_api_fetch",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )

    return result


def _fetch_repo_file_text_at_ref_sync(
    *,
    repo_full_name: str,
    filepath: str,
    ref: str,
    token: str,
    max_bytes: int = 400_000,
) -> str | None:
    """GET /repos/.../contents/{path}?ref= for a single file at ``ref`` (e.g. PR head SHA)."""
    filepath = filepath.strip()
    if not filepath or "/" not in repo_full_name or not ref or not token:
        return None
    quoted_path = "/".join(parse.quote(seg, safe="") for seg in filepath.split("/"))
    url = (
        f"https://api.github.com/repos/{repo_full_name}/contents/{quoted_path}"
        f"?ref={parse.quote(ref, safe='')}"
    )
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "codesense-poc",
    }
    try:
        req = request.Request(url=url, headers=headers, method="GET")
        with request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("type") != "file":
        return None
    size = payload.get("size", 0)
    if isinstance(size, int) and size > max_bytes:
        return None
    encoding = payload.get("encoding")
    body_b64 = payload.get("content")
    if encoding == "base64" and isinstance(body_b64, str):
        raw = base64.b64decode("".join(body_b64.split()))
        if len(raw) > max_bytes:
            raw = raw[:max_bytes]
        return raw.decode("utf-8", errors="replace")
    dl = payload.get("download_url")
    if isinstance(dl, str) and isinstance(size, int) and size <= max_bytes:
        try:
            dreq = request.Request(
                url=dl,
                headers={
                    "Authorization": f"Bearer {token}",
                    "User-Agent": "codesense-poc",
                },
                method="GET",
            )
            with request.urlopen(dreq, timeout=20) as dresp:
                raw = dresp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                return None
            return raw.decode("utf-8", errors="replace")
        except Exception:
            return None
    return None


def _build_pr_head_file_bundle_sync(
    *,
    repo_full_name: str,
    paths: list[str],
    head_sha: str,
    token: str,
    max_total: int,
) -> str:
    parts: list[str] = []
    used = 0
    for path in paths:
        if used >= max_total:
            break
        room = max_total - used
        if room < 100:
            break
        # No ``per_file_cap < 400`` early exit — that skipped later PR files (e.g. small
        # ``some-file4.txt``) once budget got tight, so head bundle lacked paths the coder patches.
        per_file_cap = min(80_000, max(room - 80, 0))
        if per_file_cap < 64:
            break
        text = _fetch_repo_file_text_at_ref_sync(
            repo_full_name=repo_full_name,
            filepath=path,
            ref=head_sha,
            token=token,
            max_bytes=per_file_cap,
        )
        if not text:
            continue
        header = f"===== {path} (PR head — '-' lines in your patch must match this) =====\n"
        chunk = header + text
        if not chunk.endswith("\n"):
            chunk += "\n"
        if len(chunk) > room:
            chunk = chunk[: max(0, room - 20)] + "\n...<truncated>\n"
        parts.append(chunk)
        used += len(chunk)
    return "\n".join(parts)


def _fetch_pr_checkout_sync(
    *, repo_full_name: str, pr_number: int, token: str
) -> GitHubPRCheckoutResult:
    if not token:
        return GitHubPRCheckoutResult(
            found=False,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
    if "/" not in repo_full_name or pr_number <= 0:
        return GitHubPRCheckoutResult(
            found=False,
            error_type="invalid_input",
            error_message="Invalid repo_full_name or pr_number.",
        )

    url = f"https://api.github.com/repos/{repo_full_name}/pulls/{pr_number}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "codesense-poc",
    }
    req = request.Request(url=url, headers=headers, method="GET")

    try:
        with request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        status = int(exc.code)
        if status == 401:
            return GitHubPRCheckoutResult(
                found=False,
                error_type="auth_failed",
                error_message="GitHub API returned 401 Unauthorized.",
                http_status=status,
            )
        if status == 403:
            return GitHubPRCheckoutResult(
                found=False,
                error_type="access_denied_or_rate_limited",
                error_message="GitHub API returned 403 Forbidden (permission or rate limit).",
                http_status=status,
            )
        if status == 404:
            return GitHubPRCheckoutResult(
                found=False,
                error_type="repo_or_pr_not_found",
                error_message="GitHub API returned 404 Not Found for repo or PR.",
                http_status=status,
            )
        return GitHubPRCheckoutResult(
            found=False,
            error_type="http_error",
            error_message=f"GitHub PR API returned HTTP {status}.",
            http_status=status,
        )
    except TimeoutError:
        return GitHubPRCheckoutResult(
            found=False,
            error_type="network_timeout",
            error_message="Timed out calling GitHub PR API.",
        )
    except error.URLError as exc:
        return GitHubPRCheckoutResult(
            found=False,
            error_type="network_error",
            error_message=f"Network error calling GitHub PR API: {exc.reason}",
        )
    except json.JSONDecodeError:
        return GitHubPRCheckoutResult(
            found=False,
            error_type="invalid_json",
            error_message="GitHub PR API response was not valid JSON.",
        )

    if not isinstance(payload, dict):
        return GitHubPRCheckoutResult(
            found=False,
            error_type="unexpected_payload",
            error_message="GitHub PR API returned unexpected payload.",
        )

    raw_head = payload.get("head")
    raw_base = payload.get("base")
    head: dict[str, object] = raw_head if isinstance(raw_head, dict) else {}
    base: dict[str, object] = raw_base if isinstance(raw_base, dict) else {}

    raw_head_sha = head.get("sha")
    raw_head_ref = head.get("ref")
    raw_base_ref = base.get("ref")

    raw_head_repo = head.get("repo")
    head_repo: dict[str, object] = (
        raw_head_repo if isinstance(raw_head_repo, dict) else {}
    )
    raw_clone_url = head_repo.get("clone_url")
    raw_head_repo_name = head_repo.get("full_name")

    head_sha = raw_head_sha if isinstance(raw_head_sha, str) else None
    head_ref = raw_head_ref if isinstance(raw_head_ref, str) else None
    base_ref = raw_base_ref if isinstance(raw_base_ref, str) else None
    clone_url = raw_clone_url if isinstance(raw_clone_url, str) else None

    if not head_sha or not clone_url:
        return GitHubPRCheckoutResult(
            found=False,
            error_type="missing_checkout_info",
            error_message="PR checkout metadata missing head sha or clone url.",
        )

    return GitHubPRCheckoutResult(
        found=True,
        head_sha=head_sha,
        head_ref=head_ref,
        base_ref=base_ref,
        clone_url=clone_url,
        head_repo_full_name=(
            raw_head_repo_name if isinstance(raw_head_repo_name, str) else None
        ),
    )


async def fetch_pr_checkout(
    *, repo_full_name: str, pr_number: int, token: str | None
) -> GitHubPRCheckoutResult:
    if not token:
        result = GitHubPRCheckoutResult(
            found=False,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
        logger.warning(
            "GitHub PR checkout fetch failed",
            extra={
                "stage": "github_api_pr_checkout",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )
        return result

    result = await asyncio.to_thread(
        _fetch_pr_checkout_sync,
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        token=token,
    )

    if result.found:
        logger.info(
            "GitHub PR checkout fetched",
            extra={
                "stage": "github_api_pr_checkout",
                "status": "ok",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "head_ref": result.head_ref,
                    "base_ref": result.base_ref,
                },
            },
        )
    else:
        logger.warning(
            "GitHub PR checkout fetch failed",
            extra={
                "stage": "github_api_pr_checkout",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )

    return result


async def fetch_pr_head_file_bundle_for_paths(
    *,
    repo_full_name: str,
    pr_number: int,
    paths: list[str],
    token: str | None,
    max_total: int,
) -> tuple[str | None, str]:
    """
    Resolve PR head SHA and fetch decoded text for each path at that commit.
    Returns ``(head_sha, bundle)``; bundle may be empty if checkout or all reads fail.
    """
    if not token or not paths:
        return None, ""
    checkout = await fetch_pr_checkout(
        repo_full_name=repo_full_name, pr_number=pr_number, token=token
    )
    if not checkout.found or not checkout.head_sha:
        return None, ""
    bundle = await asyncio.to_thread(
        _build_pr_head_file_bundle_sync,
        repo_full_name=repo_full_name,
        paths=paths,
        head_sha=checkout.head_sha,
        token=token,
        max_total=max_total,
    )
    return checkout.head_sha, bundle


def _post_pr_comment_sync(
    *, repo_full_name: str, pr_number: int, token: str, body: str
) -> GitHubCommentPostResult:
    if not token:
        return GitHubCommentPostResult(
            posted=False,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )

    if "/" not in repo_full_name or pr_number <= 0:
        return GitHubCommentPostResult(
            posted=False,
            error_type="invalid_input",
            error_message="Invalid repo_full_name or pr_number.",
        )

    url = f"https://api.github.com/repos/{repo_full_name}/issues/{pr_number}/comments"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "codesense-poc",
        "Content-Type": "application/json",
    }
    payload = json.dumps({"body": body}).encode("utf-8")
    req = request.Request(url=url, headers=headers, method="POST", data=payload)

    try:
        with request.urlopen(req, timeout=10) as resp:
            status = int(resp.status)
            raw_body = resp.read().decode("utf-8")
            if status in (200, 201):
                html_url: str | None = None
                if raw_body:
                    try:
                        body_obj = json.loads(raw_body)
                        if isinstance(body_obj, dict):
                            url = body_obj.get("html_url")
                            html_url = str(url) if url else None
                    except json.JSONDecodeError:
                        pass
                return GitHubCommentPostResult(
                    posted=True, http_status=status, html_url=html_url
                )
            return GitHubCommentPostResult(
                posted=False,
                error_type="http_error",
                error_message=f"GitHub comment API returned HTTP {status}.",
                http_status=status,
            )
    except error.HTTPError as exc:
        status = int(exc.code)
        if status == 401:
            return GitHubCommentPostResult(
                posted=False,
                error_type="auth_failed",
                error_message="GitHub API returned 401 Unauthorized.",
                http_status=status,
            )
        if status == 403:
            return GitHubCommentPostResult(
                posted=False,
                error_type="access_denied_or_rate_limited",
                error_message="GitHub API returned 403 Forbidden (permission or rate limit).",
                http_status=status,
            )
        if status == 404:
            return GitHubCommentPostResult(
                posted=False,
                error_type="repo_or_pr_not_found",
                error_message="GitHub API returned 404 Not Found for repo or PR.",
                http_status=status,
            )
        return GitHubCommentPostResult(
            posted=False,
            error_type="http_error",
            error_message=f"GitHub comment API returned HTTP {status}.",
            http_status=status,
        )
    except TimeoutError:
        return GitHubCommentPostResult(
            posted=False,
            error_type="network_timeout",
            error_message="Timed out calling GitHub comment API.",
        )
    except error.URLError as exc:
        return GitHubCommentPostResult(
            posted=False,
            error_type="network_error",
            error_message=f"Network error calling GitHub comment API: {exc.reason}",
        )


async def post_pr_comment(
    *, repo_full_name: str, pr_number: int, token: str | None, body: str
) -> GitHubCommentPostResult:
    if not token:
        result = GitHubCommentPostResult(
            posted=False,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
        logger.warning(
            "GitHub PR comment post failed",
            extra={
                "stage": "github_api_comment",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )
        return result

    result = await asyncio.to_thread(
        _post_pr_comment_sync,
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        token=token,
        body=body,
    )

    if result.posted:
        logger.info(
            "GitHub PR comment posted",
            extra={
                "stage": "github_api_comment",
                "status": "posted",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "http_status": result.http_status,
                },
            },
        )
    else:
        logger.warning(
            "GitHub PR comment post failed",
            extra={
                "stage": "github_api_comment",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )

    return result


def _fetch_pr_head_sync(
    *, repo_full_name: str, pr_number: int, token: str
) -> GitHubPRHeadResult:
    if not token:
        return GitHubPRHeadResult(
            found=False,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
    if "/" not in repo_full_name or pr_number <= 0:
        return GitHubPRHeadResult(
            found=False,
            error_type="invalid_input",
            error_message="Invalid repo_full_name or pr_number.",
        )

    url = f"https://api.github.com/repos/{repo_full_name}/pulls/{pr_number}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "codesense-poc",
    }
    req = request.Request(url=url, headers=headers, method="GET")

    try:
        with request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        status = int(exc.code)
        if status == 401:
            return GitHubPRHeadResult(
                found=False,
                error_type="auth_failed",
                error_message="GitHub API returned 401 Unauthorized.",
                http_status=status,
            )
        if status == 403:
            return GitHubPRHeadResult(
                found=False,
                error_type="access_denied_or_rate_limited",
                error_message="GitHub API returned 403 Forbidden (permission or rate limit).",
                http_status=status,
            )
        if status == 404:
            return GitHubPRHeadResult(
                found=False,
                error_type="repo_or_pr_not_found",
                error_message="GitHub API returned 404 Not Found for repo or PR.",
                http_status=status,
            )
        return GitHubPRHeadResult(
            found=False,
            error_type="http_error",
            error_message=f"GitHub PR API returned HTTP {status}.",
            http_status=status,
        )
    except TimeoutError:
        return GitHubPRHeadResult(
            found=False,
            error_type="network_timeout",
            error_message="Timed out calling GitHub PR API.",
        )
    except error.URLError as exc:
        return GitHubPRHeadResult(
            found=False,
            error_type="network_error",
            error_message=f"Network error calling GitHub PR API: {exc.reason}",
        )
    except json.JSONDecodeError:
        return GitHubPRHeadResult(
            found=False,
            error_type="invalid_json",
            error_message="GitHub PR API response was not valid JSON.",
        )

    if not isinstance(payload, dict):
        return GitHubPRHeadResult(
            found=False,
            error_type="unexpected_payload",
            error_message="GitHub PR API returned unexpected payload.",
        )

    raw_head = payload.get("head")
    raw_base = payload.get("base")
    head: dict[str, object] = raw_head if isinstance(raw_head, dict) else {}
    base: dict[str, object] = raw_base if isinstance(raw_base, dict) else {}
    raw_head_ref = head.get("ref")
    raw_head_sha = head.get("sha")
    raw_base_ref = base.get("ref")
    head_ref: str | None = raw_head_ref if isinstance(raw_head_ref, str) else None
    head_sha: str | None = raw_head_sha if isinstance(raw_head_sha, str) else None
    base_ref: str | None = raw_base_ref if isinstance(raw_base_ref, str) else None
    if not head_ref or not head_sha:
        return GitHubPRHeadResult(
            found=False,
            error_type="missing_head_info",
            error_message="PR head ref/sha missing in GitHub PR response.",
        )

    return GitHubPRHeadResult(
        found=True,
        head_ref=head_ref,
        head_sha=head_sha,
        base_ref=base_ref,
    )


async def fetch_pr_head(
    *, repo_full_name: str, pr_number: int, token: str | None
) -> GitHubPRHeadResult:
    if not token:
        result = GitHubPRHeadResult(
            found=False,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
        logger.warning(
            "GitHub PR head fetch failed",
            extra={
                "stage": "github_api_pr_head",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )
        return result

    result = await asyncio.to_thread(
        _fetch_pr_head_sync,
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        token=token,
    )

    if result.found:
        logger.info(
            "GitHub PR head fetched",
            extra={
                "stage": "github_api_pr_head",
                "status": "ok",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "head_ref": result.head_ref,
                },
            },
        )
    else:
        logger.warning(
            "GitHub PR head fetch failed",
            extra={
                "stage": "github_api_pr_head",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "pr_number": pr_number,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )

    return result


def _create_draft_pr_sync(
    *,
    repo_full_name: str,
    title: str,
    body: str,
    head_branch: str,
    base_branch: str,
    token: str,
) -> GitHubDraftPRCreateResult:
    if not token:
        return GitHubDraftPRCreateResult(
            created=False,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
    if "/" not in repo_full_name or not title or not head_branch or not base_branch:
        return GitHubDraftPRCreateResult(
            created=False,
            error_type="invalid_input",
            error_message="Invalid repo_full_name/title/head_branch/base_branch.",
        )

    url = f"https://api.github.com/repos/{repo_full_name}/pulls"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "codesense-poc",
        "Content-Type": "application/json",
    }
    payload = json.dumps(
        {
            "title": title,
            "body": body,
            "head": head_branch,
            "base": base_branch,
            "draft": True,
        }
    ).encode("utf-8")
    req = request.Request(url=url, headers=headers, method="POST", data=payload)

    owner = repo_full_name.split("/", 1)[0]

    def _find_existing_pr_for_head() -> tuple[int | None, str | None]:
        search_url = (
            f"https://api.github.com/repos/{repo_full_name}/pulls"
            f"?state=open&head={owner}:{head_branch}&base={base_branch}&per_page=1"
        )
        search_req = request.Request(url=search_url, headers=headers, method="GET")
        with request.urlopen(search_req, timeout=10) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
            if isinstance(raw, list) and raw and isinstance(raw[0], dict):
                first = raw[0]
                number = first.get("number")
                html_url = first.get("html_url")
                n = number if isinstance(number, int) else None
                u = html_url if isinstance(html_url, str) else None
                return n, u
        return None, None

    try:
        with request.urlopen(req, timeout=10) as resp:
            status = int(resp.status)
            raw = json.loads(resp.read().decode("utf-8"))
            if status in (200, 201) and isinstance(raw, dict):
                raw_number = raw.get("number")
                raw_url = raw.get("html_url")
                number = raw_number if isinstance(raw_number, int) else None
                html_url = raw_url if isinstance(raw_url, str) else None
                return GitHubDraftPRCreateResult(
                    created=True,
                    number=number,
                    html_url=html_url,
                    http_status=status,
                )
            return GitHubDraftPRCreateResult(
                created=False,
                error_type="http_error",
                error_message=f"GitHub draft PR API returned HTTP {status}.",
                http_status=status,
            )
    except error.HTTPError as exc:
        status = int(exc.code)
        if status == 401:
            return GitHubDraftPRCreateResult(
                created=False,
                error_type="auth_failed",
                error_message="GitHub API returned 401 Unauthorized.",
                http_status=status,
            )
        if status == 403:
            return GitHubDraftPRCreateResult(
                created=False,
                error_type="access_denied_or_rate_limited",
                error_message="GitHub API returned 403 Forbidden (permission or rate limit).",
                http_status=status,
            )
        if status == 404:
            return GitHubDraftPRCreateResult(
                created=False,
                error_type="repo_not_found",
                error_message="GitHub API returned 404 Not Found for repo.",
                http_status=status,
            )
        if status == 422:
            try:
                raw_error = exc.read().decode("utf-8")
            except Exception:
                raw_error = ""

            if "A pull request already exists" in raw_error:
                number: int | None = None
                html_url: str | None = None
                try:
                    number, html_url = _find_existing_pr_for_head()
                except Exception:
                    # Best effort lookup only; keep fallback without URL.
                    pass
                return GitHubDraftPRCreateResult(
                    created=False,
                    already_exists=True,
                    number=number,
                    html_url=html_url,
                    error_type="draft_pr_already_exists",
                    error_message="Draft PR already exists for this head/base pair.",
                    http_status=status,
                )
            return GitHubDraftPRCreateResult(
                created=False,
                error_type="invalid_pr_request",
                error_message="GitHub API returned 422 (invalid PR request or already exists).",
                http_status=status,
            )
        return GitHubDraftPRCreateResult(
            created=False,
            error_type="http_error",
            error_message=f"GitHub draft PR API returned HTTP {status}.",
            http_status=status,
        )
    except TimeoutError:
        return GitHubDraftPRCreateResult(
            created=False,
            error_type="network_timeout",
            error_message="Timed out calling GitHub draft PR API.",
        )
    except error.URLError as exc:
        return GitHubDraftPRCreateResult(
            created=False,
            error_type="network_error",
            error_message=f"Network error calling GitHub draft PR API: {exc.reason}",
        )
    except json.JSONDecodeError:
        return GitHubDraftPRCreateResult(
            created=False,
            error_type="invalid_json",
            error_message="GitHub draft PR API response was not valid JSON.",
        )


async def create_draft_pr(
    *,
    repo_full_name: str,
    title: str,
    body: str,
    head_branch: str,
    base_branch: str,
    token: str | None,
) -> GitHubDraftPRCreateResult:
    if not token:
        result = GitHubDraftPRCreateResult(
            created=False,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
        logger.warning(
            "GitHub draft PR create failed",
            extra={
                "stage": "github_api_draft_pr_create",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "head_branch": head_branch,
                    "base_branch": base_branch,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )
        return result

    result = await asyncio.to_thread(
        _create_draft_pr_sync,
        repo_full_name=repo_full_name,
        title=title,
        body=body,
        head_branch=head_branch,
        base_branch=base_branch,
        token=token,
    )

    if result.created:
        logger.info(
            "GitHub draft PR created",
            extra={
                "stage": "github_api_draft_pr_create",
                "status": "created",
                "data": {
                    "repo_full_name": repo_full_name,
                    "head_branch": head_branch,
                    "base_branch": base_branch,
                    "number": result.number,
                    "html_url": result.html_url,
                    "http_status": result.http_status,
                },
            },
        )
    elif result.already_exists:
        logger.info(
            "GitHub draft PR already exists",
            extra={
                "stage": "github_api_draft_pr_create",
                "status": "exists",
                "data": {
                    "repo_full_name": repo_full_name,
                    "head_branch": head_branch,
                    "base_branch": base_branch,
                    "number": result.number,
                    "html_url": result.html_url,
                    "http_status": result.http_status,
                },
            },
        )
    else:
        logger.warning(
            "GitHub draft PR create failed",
            extra={
                "stage": "github_api_draft_pr_create",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "head_branch": head_branch,
                    "base_branch": base_branch,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )

    return result


def _create_commit_sync(
    *,
    repo_full_name: str,
    parent_sha: str,
    files: list[ChangedFile],
    message: str,
    token: str,
) -> GitHubCommitCreateResult:
    """Commit ``files`` on top of ``parent_sha``. No branch points at the result yet."""
    step = "start"

    def call(method: str, path: str, body: dict[str, object] | None = None) -> dict:
        nonlocal step
        step = f"{method} {path}"
        req = request.Request(
            url=f"https://api.github.com/repos/{repo_full_name}/git/{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "codesense-poc",
                "Content-Type": "application/json",
            },
            method=method,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
        )
        with request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        base_tree = call("GET", f"commits/{parent_sha}")["tree"]["sha"]
        entries: list[dict[str, object]] = []
        for f in files:
            sha = None  # GitHub deletes the path when sha is null
            if f.content_b64 is not None:
                blob = {"content": f.content_b64, "encoding": "base64"}
                sha = call("POST", "blobs", blob)["sha"]
            entries.append({"path": f.path, "mode": f.mode, "type": "blob", "sha": sha})
        tree = call("POST", "trees", {"base_tree": base_tree, "tree": entries})["sha"]
        if tree == base_tree:
            return GitHubCommitCreateResult(
                created=False,
                error_type="no_changes",
                error_message="The patch does not change any files.",
            )
        commit = call(
            "POST", "commits", {"message": message, "tree": tree, "parents": [parent_sha]}
        )
        return GitHubCommitCreateResult(created=True, commit_sha=commit["sha"])
    except error.HTTPError as exc:
        return GitHubCommitCreateResult(
            created=False,
            error_type="http_error",
            error_message=f"GitHub returned HTTP {exc.code} for {step}.",
            http_status=int(exc.code),
        )
    except (error.URLError, TimeoutError) as exc:
        return GitHubCommitCreateResult(
            created=False,
            error_type="network_error",
            error_message=f"Network error during {step}: {exc}",
        )
    except (ValueError, KeyError, TypeError):
        return GitHubCommitCreateResult(
            created=False,
            error_type="unexpected_payload",
            error_message=f"Unexpected GitHub response for {step}.",
        )


async def create_commit(
    *,
    repo_full_name: str,
    parent_sha: str,
    files: list[ChangedFile],
    message: str,
    token: str | None,
) -> GitHubCommitCreateResult:
    if not token:
        result = GitHubCommitCreateResult(
            created=False,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
    else:
        result = await asyncio.to_thread(
            _create_commit_sync,
            repo_full_name=repo_full_name,
            parent_sha=parent_sha,
            files=files,
            message=message,
            token=token,
        )
    logger.log(
        logging.INFO if result.created else logging.WARNING,
        "GitHub commit created" if result.created else "GitHub commit create failed",
        extra={
            "stage": "github_api_commit_create",
            "status": "created" if result.created else "failed",
            "data": {
                "repo_full_name": repo_full_name,
                "parent_sha": parent_sha,
                "commit_sha": result.commit_sha,
                "error_type": result.error_type,
                "error_message": result.error_message,
                "http_status": result.http_status,
            },
        },
    )
    return result


def _create_branch_sync(
    *, repo_full_name: str, branch_name: str, sha: str, token: str
) -> GitHubBranchCreateResult:
    if not token:
        return GitHubBranchCreateResult(
            created=False,
            branch_name=branch_name,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
    if "/" not in repo_full_name or not branch_name or not sha:
        return GitHubBranchCreateResult(
            created=False,
            branch_name=branch_name,
            error_type="invalid_input",
            error_message="Invalid repo_full_name/branch_name/sha.",
        )

    url = f"https://api.github.com/repos/{repo_full_name}/git/refs"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "codesense-poc",
        "Content-Type": "application/json",
    }
    payload = json.dumps({"ref": f"refs/heads/{branch_name}", "sha": sha}).encode("utf-8")
    req = request.Request(url=url, headers=headers, method="POST", data=payload)

    try:
        with request.urlopen(req, timeout=10) as resp:
            status = int(resp.status)
            if status in (200, 201):
                return GitHubBranchCreateResult(created=True, branch_name=branch_name, http_status=status)
            return GitHubBranchCreateResult(
                created=False,
                branch_name=branch_name,
                error_type="http_error",
                error_message=f"GitHub branch API returned HTTP {status}.",
                http_status=status,
            )
    except error.HTTPError as exc:
        status = int(exc.code)
        if status == 422:
            return GitHubBranchCreateResult(
                created=False,
                branch_name=branch_name,
                error_type="branch_exists_or_invalid_ref",
                error_message="GitHub API returned 422 (branch exists or ref invalid).",
                http_status=status,
            )
        if status == 401:
            return GitHubBranchCreateResult(
                created=False,
                branch_name=branch_name,
                error_type="auth_failed",
                error_message="GitHub API returned 401 Unauthorized.",
                http_status=status,
            )
        if status == 403:
            return GitHubBranchCreateResult(
                created=False,
                branch_name=branch_name,
                error_type="access_denied_or_rate_limited",
                error_message="GitHub API returned 403 Forbidden (permission or rate limit).",
                http_status=status,
            )
        if status == 404:
            return GitHubBranchCreateResult(
                created=False,
                branch_name=branch_name,
                error_type="repo_not_found",
                error_message="GitHub API returned 404 Not Found for repo.",
                http_status=status,
            )
        return GitHubBranchCreateResult(
            created=False,
            branch_name=branch_name,
            error_type="http_error",
            error_message=f"GitHub branch API returned HTTP {status}.",
            http_status=status,
        )
    except TimeoutError:
        return GitHubBranchCreateResult(
            created=False,
            branch_name=branch_name,
            error_type="network_timeout",
            error_message="Timed out calling GitHub branch API.",
        )
    except error.URLError as exc:
        return GitHubBranchCreateResult(
            created=False,
            branch_name=branch_name,
            error_type="network_error",
            error_message=f"Network error calling GitHub branch API: {exc.reason}",
        )


async def create_branch(
    *, repo_full_name: str, branch_name: str, sha: str, token: str | None
) -> GitHubBranchCreateResult:
    if not token:
        result = GitHubBranchCreateResult(
            created=False,
            branch_name=branch_name,
            error_type="auth_missing_token",
            error_message="GITHUB_TOKEN is not configured.",
        )
        logger.warning(
            "GitHub branch create failed",
            extra={
                "stage": "github_api_branch_create",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "branch_name": branch_name,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )
        return result

    result = await asyncio.to_thread(
        _create_branch_sync,
        repo_full_name=repo_full_name,
        branch_name=branch_name,
        sha=sha,
        token=token,
    )

    if result.created:
        logger.info(
            "GitHub branch created",
            extra={
                "stage": "github_api_branch_create",
                "status": "created",
                "data": {
                    "repo_full_name": repo_full_name,
                    "branch_name": result.branch_name,
                    "http_status": result.http_status,
                },
            },
        )
    else:
        logger.warning(
            "GitHub branch create failed",
            extra={
                "stage": "github_api_branch_create",
                "status": "failed",
                "data": {
                    "repo_full_name": repo_full_name,
                    "branch_name": result.branch_name,
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                    "http_status": result.http_status,
                },
            },
        )

    return result
