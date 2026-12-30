"""Claude client. Every agent asks for a typed object back, never free text."""
from __future__ import annotations

from typing import Protocol, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def ask(self, system: str, prompt: str, out: type[T], strong: bool = False) -> T: ...


class Claude:
    def __init__(self, fast: str, strong: str):
        self.client = anthropic.Anthropic(max_retries=4)  # reads ANTHROPIC_API_KEY
        self.fast, self.strong = fast, strong

    def ask(self, system: str, prompt: str, out: type[T], strong: bool = False) -> T:
        why = ""
        for _ in range(2):  # an answer that doesn't fit the schema is worth one more try
            try:
                r = self.client.messages.parse(
                    model=self.strong if strong else self.fast,
                    max_tokens=16000,
                    system=system,
                    messages=[{"role": "user", "content": prompt}],
                    output_format=out,
                )
            except ValidationError:
                why = "it was cut off"
                continue
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
                raise LLMError("Claude didn't accept the API key. Check ANTHROPIC_API_KEY in .env.") from None
            except TypeError as e:
                if "authentication" not in str(e):
                    raise
                raise LLMError("There's no Claude API key yet. Put ANTHROPIC_API_KEY in .env.") from None
            except anthropic.NotFoundError:
                raise LLMError("Claude doesn't know the model name in config.yaml.") from None
            except anthropic.RateLimitError:
                raise LLMError("Claude's rate limit was hit. Try again in a few minutes.") from None
            except anthropic.APIStatusError as e:
                raise LLMError(f"Claude answered with an error ({e.status_code}): {e.message}"[:300]) from None
            except anthropic.APIConnectionError:
                raise LLMError("Couldn't reach Claude. Check the internet connection.") from None
            if r.stop_reason == "end_turn" and r.parsed_output is not None:
                return r.parsed_output
            why = r.stop_reason or "empty"
            if why == "refusal":
                break
        raise LLMError(f"No usable answer from the model ({why}).")
