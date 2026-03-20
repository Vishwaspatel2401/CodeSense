from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from litellm import acompletion

logger = logging.getLogger("codesense.llm")

# Minimum delay before each LLM request to avoid bursting OpenRouter (Hunter -> Coder -> Evaluator).
MIN_DELAY_BEFORE_LLM_SECONDS = 5.0


class LLMClientError(RuntimeError):
    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type


class OpenRouterClient:
    def __init__(self, *, model_name: str, api_key: str) -> None:
        self.model_name = model_name
        self.api_key = api_key

    @staticmethod
    def _classify_error(exc: Exception) -> str:
        text = str(exc).lower()
        name = exc.__class__.__name__.lower()

        if "timeout" in text or "timeout" in name:
            return "timeout"
        if "rate" in text and "limit" in text:
            return "rate_limit"
        if "401" in text or "unauthorized" in text or "auth" in text:
            return "auth"
        if "context" in text and "length" in text:
            return "context_length"
        if "404" in text or "not found" in text or "no endpoints" in text:
            return "not_found"
        return "provider_error"

    async def complete_text(
        self,
        *,
        request_id: str,
        bug_id: str,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: int = 30,
        max_tokens: int = 1200,
        temperature: float = 0.1,
        max_retries: int = 1,
    ) -> str:
        if not self.api_key:
            raise LLMClientError("missing_api_key", "OpenRouter API key is not configured.")

        await asyncio.sleep(MIN_DELAY_BEFORE_LLM_SECONDS)

        attempts = max(1, max_retries + 1)
        last_error: LLMClientError | None = None

        # LiteLLM needs provider in the model id for OpenRouter routing
        model_for_litellm = (
            self.model_name
            if self.model_name.startswith("openrouter/")
            else f"openrouter/{self.model_name}"
        )

        for attempt in range(1, attempts + 1):
            start = time.perf_counter()
            try:
                response = await asyncio.wait_for(
                    acompletion(
                        model=model_for_litellm,
                        api_key=self.api_key,
                        base_url="https://openrouter.ai/api/v1",
                        messages=[
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        max_tokens=max_tokens,
                        temperature=temperature,
                    ),
                    timeout=timeout_seconds,
                )

                response_obj: Any = response
                content = response_obj.choices[0].message.content
                text = content if isinstance(content, str) else str(content)
                text = text.strip()
                if not text:
                    raise LLMClientError("empty_response", "OpenRouter returned empty content.")

                logger.info(
                    "LLM completion succeeded",
                    extra={
                        "request_id": request_id,
                        "bug_id": bug_id,
                        "stage": "llm_completion",
                        "status": "success",
                        "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                        "data": {
                            "model": self.model_name,
                            "attempt": attempt,
                        },
                    },
                )
                return text
            except asyncio.TimeoutError as exc:
                last_error = LLMClientError("timeout", "OpenRouter request timed out.")
                error_type = "timeout"
                error_message = str(last_error)
            except LLMClientError as exc:
                last_error = exc
                error_type = exc.error_type
                error_message = str(exc)
            except Exception as exc:  # pragma: no cover - provider/network variance
                error_type = self._classify_error(exc)
                error_message = str(exc)
                last_error = LLMClientError(error_type, f"OpenRouter request failed: {error_message}")

            retrying = attempt < attempts
            logger.warning(
                "LLM completion failed",
                extra={
                    "request_id": request_id,
                    "bug_id": bug_id,
                    "stage": "llm_completion",
                    "status": "failed",
                    "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                    "data": {
                        "model": self.model_name,
                        "attempt": attempt,
                        "retrying": retrying,
                        "error_type": error_type,
                        "error_message": error_message,
                    },
                },
            )

            if retrying:
                delay = 4.0 * attempt if error_type == "rate_limit" else 2.0 * attempt
                if error_type == "not_found":
                    delay = 0.5  # bad model id; quick fail on retry
                await asyncio.sleep(delay)

        raise last_error or LLMClientError("provider_error", "OpenRouter request failed.")

    def complete_text_sync(
        self,
        *,
        request_id: str,
        bug_id: str,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: int = 30,
        max_tokens: int = 1200,
        temperature: float = 0.1,
        max_retries: int = 1,
    ) -> str:
        """For sync call sites (e.g. sandbox thread in :mod:`app.services.docker_executor`)."""
        return asyncio.run(
            self.complete_text(
                request_id=request_id,
                bug_id=bug_id,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                timeout_seconds=timeout_seconds,
                max_tokens=max_tokens,
                temperature=temperature,
                max_retries=max_retries,
            )
        )
