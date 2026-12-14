"""Token prices and cost amounts for AI requests."""

from __future__ import annotations

PER_TOKENS = 1_000_000


def cost_for(prompt_tokens: int, completion_tokens: int, input_per_million: float, output_per_million: float) -> float:
    return (prompt_tokens * input_per_million + completion_tokens * output_per_million) / PER_TOKENS


def format_cost(usd: float) -> str:
    """Two decimals normally; four when the amount is under a cent, so small pages stay visible."""
    if usd >= 0.01 or usd == 0:
        return f"${usd:.2f}"
    return f"${usd:.4f}"


def format_prices(input_per_million: float, output_per_million: float) -> str:
    return f"${input_per_million:.2f} per 1M input tokens, ${output_per_million:.2f} per 1M output tokens"
