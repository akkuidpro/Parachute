"""The Provider interface every model backend implements."""

from __future__ import annotations

import logging
import random
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, TypeVar

log = logging.getLogger("parachute.providers")


class ProviderError(RuntimeError):
    """A model call failed. `message` is written for the user."""

    def __init__(self, message: str, *, retryable: bool = False, code: str = "", stop_provider: bool = False):
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.code = code
        # True when this provider must not be used again this session (e.g. plan usage limit).
        self.stop_provider = stop_provider


@dataclass
class TextDelta:
    text: str


@dataclass
class Done:
    text: str
    output: list[dict[str, Any]] = field(default_factory=list)  # raw output items (tool calls come here in stage 4)


Event = TextDelta | Done


class Provider(ABC):
    name: str = "provider"

    @abstractmethod
    def describe(self) -> str:
        """One line for status output, e.g. 'ChatGPT (you@example.com), model gpt-x'."""

    @abstractmethod
    def list_models(self) -> list[str]:
        ...

    @abstractmethod
    def stream(
        self,
        *,
        instructions: str,
        input: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> Iterator[Event]:
        """Yield TextDelta events, then exactly one Done. Raise ProviderError on failure."""

    def close(self) -> None:
        """Release resources (e.g. a child process). Default: nothing to do."""

    def complete(self, *, instructions: str, input: list[dict[str, Any]], tools=None) -> Done:
        for event in self.stream(instructions=instructions, input=input, tools=tools):
            if isinstance(event, Done):
                return event
        raise ProviderError("The model reply ended early. Try again.", retryable=True)


T = TypeVar("T")


def with_retries(
    fn: Callable[[], T],
    *,
    max_retries: int,
    sleep: Callable[[float], None] = time.sleep,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
) -> T:
    """Run fn, retrying retryable ProviderErrors with exponential backoff and jitter."""
    attempt = 0
    while True:
        try:
            return fn()
        except ProviderError as e:
            if not e.retryable or attempt >= max_retries:
                raise
            delay = min(max_delay, base_delay * 2**attempt) * (0.5 + random.random() / 2)
            log.warning("Model call failed (%s); retry %d/%d in %.1fs", e.code or "error", attempt + 1, max_retries, delay)
            sleep(delay)
            attempt += 1
