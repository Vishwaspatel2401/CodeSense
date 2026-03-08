from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib import error, request


def _fetch_pr_changed_files_sync(
    *, repo_full_name: str, pr_number: int, token: str
) -> list[str]:
    if not token or "/" not in repo_full_name or pr_number <= 0:
        return []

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
    except (error.URLError, TimeoutError, json.JSONDecodeError):
        return []

    if not isinstance(payload, list):
        return []

    files: list[str] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        filename = item.get("filename")
        if isinstance(filename, str) and filename:
            files.append(filename)
    return files


async def fetch_pr_changed_files(
    *, repo_full_name: str, pr_number: int, token: str | None
) -> list[str]:
    if not token:
        return []

    return await asyncio.to_thread(
        _fetch_pr_changed_files_sync,
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        token=token,
    )
