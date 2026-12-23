from dataclasses import dataclass


@dataclass
class LLMResult:
    text: str
    input_tokens: int
    output_tokens: int
    estimated: bool = False   # True when tokens come from the chars/4 heuristic, not an API usage report


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)
