from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from urllib import error, request


logger = logging.getLogger("codesense.github_api")


@dataclass(slots=True)
class GitHubPRFilesFetchResult:
    files: list[str]
    error_type: str | None = None
    error_message: str | None = None
    http_status: int | None = None


@dataclass(slots=True)
class GitHubCommentPostResult:
    posted: bool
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
    for item in payload:
        if not isinstance(item, dict):
            continue
        filename = item.get("filename")
        if isinstance(filename, str) and filename:
            files.append(filename)
    return GitHubPRFilesFetchResult(files=files)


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
            if status in (200, 201):
                return GitHubCommentPostResult(posted=True, http_status=status)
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
