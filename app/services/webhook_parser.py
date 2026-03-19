from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ValidationError


class PullRequestRef(BaseModel):
    url: str | None = None


class IssueRef(BaseModel):
    number: int | None = None
    pull_request: PullRequestRef | None = None


class CommentRef(BaseModel):
    body: str = ""


class IssueCommentPayload(BaseModel):
    issue: IssueRef
    comment: CommentRef


class WebhookParseResult(BaseModel):
    accepted: bool
    reason: str
    payload: IssueCommentPayload | None = None
    installation_id: int | None = None


def parse_codesense_webhook(
    *, event_name: str | None, payload: dict[str, Any], mention: str = "@CodeSense"
) -> WebhookParseResult:
    if event_name != "issue_comment":
        return WebhookParseResult(
            accepted=False,
            reason="Ignored: only issue_comment events are supported in POC",
        )

    try:
        parsed = IssueCommentPayload.model_validate(payload)
    except ValidationError:
        return WebhookParseResult(
            accepted=False,
            reason="Ignored: malformed issue_comment payload",
        )

    if parsed.issue.pull_request is None:
        return WebhookParseResult(
            accepted=False,
            reason="Ignored: issue_comment is not for a pull request",
        )

    if mention.lower() not in parsed.comment.body.lower():
        return WebhookParseResult(
            accepted=False,
            reason="Ignored: not a PR comment with @CodeSense",
        )

    raw_installation = payload.get("installation")
    installation_id: int | None = (
        raw_installation.get("id")
        if isinstance(raw_installation, dict)
        else None
    )

    return WebhookParseResult(
        accepted=True,
        reason="Accepted",
        payload=parsed,
        installation_id=installation_id,
    )
