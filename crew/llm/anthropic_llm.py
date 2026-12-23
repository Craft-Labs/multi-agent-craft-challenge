"""Live Claude backend. Same prompts, same JSON contract as the mock - only the brain changes.

Needs ANTHROPIC_API_KEY. Token counts come from the API's usage metadata (not estimated), so
benchmark numbers produced with this backend are the ones to quote.
NOTE: the POC's executable QA checks are specific to the reading-list domain pack.
"""
import os

from .base import LLMResult


class AnthropicLLM:
    def __init__(self, model: str = "claude-sonnet-4-5", max_tokens: int = 4096):
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise RuntimeError("ANTHROPIC_API_KEY is not set; use --llm mock or export the key.")
        from langchain_anthropic import ChatAnthropic
        self._chat = ChatAnthropic(model=model, temperature=0, max_tokens=max_tokens)

    def complete(self, role: str, system: str, user: str) -> LLMResult:
        from langchain_core.messages import HumanMessage, SystemMessage
        msg = self._chat.invoke([SystemMessage(content=system), HumanMessage(content=user)])
        usage = msg.usage_metadata or {}
        text = msg.content if isinstance(msg.content, str) else "".join(
            b.get("text", "") for b in msg.content if isinstance(b, dict))
        return LLMResult(text, usage.get("input_tokens", 0), usage.get("output_tokens", 0), estimated=False)
