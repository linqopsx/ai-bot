import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from time import sleep
from typing import TypeVar

from openai import APIConnectionError, APIError, APIStatusError, OpenAI, RateLimitError
from openai.types.chat import ChatCompletionMessageParam

from ai_news_bot.config import Settings

logger = logging.getLogger(__name__)
T = TypeVar("T")


class LLMRequestError(RuntimeError):
    pass


class LLMConfigurationError(ValueError):
    pass


class LLMClient:
    def __init__(
        self,
        client: OpenAI,
        model: str,
        max_retries: int,
        reasoning_effort: str | None = None,
    ) -> None:
        self.client = client
        self.model = model
        self.max_retries = max_retries
        self.reasoning_effort = reasoning_effort

    def complete(
        self,
        system: str,
        user: str,
        parse: Callable[[str], T],
        *,
        json_mode: bool = False,
    ) -> T:
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        extra_kwargs: dict[str, object] = {}
        if json_mode:
            extra_kwargs["response_format"] = {"type": "json_object"}
        if self.reasoning_effort:
            extra_kwargs["reasoning_effort"] = self.reasoning_effort
        for attempt in range(self.max_retries + 1):
            try:
                result = self.client.chat.completions.create(
                    model=self.model, messages=messages, **extra_kwargs,
                )
                content = result.choices[0].message.content if result.choices else None
                if not content or not content.strip():
                    raise ValueError("Empty LLM response")
                return parse(content.strip())
            except (APIError, ValueError) as exc:
                retryable = isinstance(exc, (ValueError, APIConnectionError, RateLimitError))
                if isinstance(exc, APIStatusError):
                    retryable = retryable or exc.status_code in (408, 409) or exc.status_code >= 500
                detail = type(exc).__name__
                if isinstance(exc, APIStatusError):
                    detail += f" (HTTP {exc.status_code})"
                if not retryable or attempt == self.max_retries:
                    raise LLMRequestError(f"LLM failed after {attempt + 1} attempt(s): {detail}") from None
                logger.warning("Retrying LLM after attempt %d: %s", attempt + 1, detail)
                if isinstance(exc, APIError):
                    sleep(2 ** min(attempt, 3))

        raise AssertionError("LLM retry count must be nonnegative")


@contextmanager
def open_llm(settings: Settings) -> Iterator[LLMClient]:
    key = settings.llm_api_key.get_secret_value().strip() if settings.llm_api_key else ""
    if not key or key == "your-api-key-here":
        raise LLMConfigurationError("Set LLM_API_KEY in .env or the environment")
    with OpenAI(
        base_url=str(settings.llm_base_url),
        api_key=key,
        timeout=settings.llm_timeout_seconds,
        max_retries=0,
    ) as client:
        yield LLMClient(client, settings.llm_model, settings.llm_max_retries, settings.llm_reasoning_effort)
