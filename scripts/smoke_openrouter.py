from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

# Allow direct execution via `python scripts/smoke_openrouter.py`.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import settings
from app.integrations.llm_client import LLMClientError, OpenRouterClient


async def main() -> None:
    if not settings.openrouter_api_key:
        raise SystemExit("OPENROUTER_API_KEY is not configured in environment.")

    client = OpenRouterClient(
        model_name=settings.model_name,
        api_key=settings.openrouter_api_key.get_secret_value(),
    )

    request_id = str(uuid.uuid4())
    bug_id = "smoke-openrouter"

    try:
        text = await client.complete_text(
            request_id=request_id,
            bug_id=bug_id,
            system_prompt="You are a concise coding assistant.",
            user_prompt="Reply with exactly: OPENROUTER_SMOKE_OK",
            timeout_seconds=30,
            max_tokens=64,
            temperature=0,
            max_retries=1,
        )
    except LLMClientError as exc:
        raise SystemExit(f"Smoke test failed ({exc.error_type}): {exc}") from exc

    print("request_id:", request_id)
    print("model:", settings.model_name)
    print("response:", text)


if __name__ == "__main__":
    asyncio.run(main())
