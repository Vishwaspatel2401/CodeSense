from __future__ import annotations

from datetime import UTC, datetime
import json
import logging
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger("codesense.agent_io")


def _truncate(value: str, max_chars: int) -> str:
    if len(value) <= max_chars:
        return value
    return value[: max_chars - 24] + "\n...<truncated>\n"


def _normalize_value(value: Any, max_chars: int) -> Any:
    if isinstance(value, str):
        return _truncate(value, max_chars=max_chars)
    if isinstance(value, dict):
        return {k: _normalize_value(v, max_chars=max_chars) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_value(v, max_chars=max_chars) for v in value]
    return value


def log_agent_io(
    *,
    agent: str,
    direction: str,
    request_id: str,
    bug_id: str,
    payload: dict[str, Any],
) -> None:
    if not settings.agent_io_log_enabled:
        return

    try:
        path = Path(settings.agent_io_log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        normalized = _normalize_value(payload, max_chars=settings.agent_io_log_max_chars)
        body = json.dumps(normalized, indent=2, ensure_ascii=False)
        block = (
            f"[{datetime.now(UTC).isoformat()}] {agent.upper()} {direction.upper()}\n"
            f"request_id={request_id} bug_id={bug_id}\n"
            f"{body}\n"
            f"{'-' * 80}\n"
        )
        with path.open("a", encoding="utf-8") as f:
            f.write(block)
    except Exception as exc:
        logger.warning("Failed writing agent_io log", extra={"error": str(exc)})
