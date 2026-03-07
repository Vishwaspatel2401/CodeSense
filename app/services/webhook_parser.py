from __future__ import annotations

from typing import Any


def is_pr_comment_event(payload: dict[str, Any]) -> bool:
    issue = payload.get("issue")
    if not isinstance(issue, dict):
        return False
    return isinstance(issue.get("pull_request"), dict)


def extract_comment_body(payload: dict[str, Any]) -> str:
    comment = payload.get("comment")
    if not isinstance(comment, dict):
        return ""

    body = comment.get("body", "")
    return body if isinstance(body, str) else ""


def should_trigger_codesense(payload: dict[str, Any], mention: str = "@CodeSense") -> bool:
    if not is_pr_comment_event(payload):
        return False
    body = extract_comment_body(payload)
    return mention.lower() in body.lower()
