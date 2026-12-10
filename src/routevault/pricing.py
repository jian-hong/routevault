"""Token cost estimation per provider and model (USD per 1M tokens)."""

from __future__ import annotations

import math
from dataclasses import dataclass

from routevault.models import ChatMessage


@dataclass(frozen=True, slots=True)
class ModelRate:
    """USD price per 1,000,000 input and output tokens."""

    input_per_1m: float
    output_per_1m: float


DEFAULT_FALLBACK_RATE = ModelRate(input_per_1m=2.50, output_per_1m=10.00)
ZERO_RATE = ModelRate(input_per_1m=0.0, output_per_1m=0.0)

BUILTIN_RATES: dict[tuple[str, str], ModelRate] = {
    # OpenAI
    ("openai", "gpt-4o"): ModelRate(input_per_1m=2.50, output_per_1m=10.00),
    ("openai", "gpt-4o-mini"): ModelRate(input_per_1m=0.15, output_per_1m=0.60),
    ("openai", "gpt-4.1"): ModelRate(input_per_1m=2.00, output_per_1m=8.00),
    ("openai", "gpt-4.1-mini"): ModelRate(input_per_1m=0.40, output_per_1m=1.60),
    ("openai", "o3-mini"): ModelRate(input_per_1m=1.10, output_per_1m=4.40),
    # Anthropic
    ("anthropic", "claude-3-5-sonnet-latest"): ModelRate(input_per_1m=3.00, output_per_1m=15.00),
    ("anthropic", "claude-3-5-sonnet"): ModelRate(input_per_1m=3.00, output_per_1m=15.00),
    ("anthropic", "claude-3-7-sonnet-latest"): ModelRate(input_per_1m=3.00, output_per_1m=15.00),
    ("anthropic", "claude-sonnet-4-0"): ModelRate(input_per_1m=3.00, output_per_1m=15.00),
    ("anthropic", "claude-3-5-haiku-latest"): ModelRate(input_per_1m=0.80, output_per_1m=4.00),
    ("anthropic", "claude-3-5-haiku"): ModelRate(input_per_1m=0.80, output_per_1m=4.00),
    # Groq
    ("groq", "llama-3.3-70b-versatile"): ModelRate(input_per_1m=0.59, output_per_1m=0.79),
    ("groq", "llama-3.1-8b-instant"): ModelRate(input_per_1m=0.05, output_per_1m=0.08),
    ("groq", "mixtral-8x7b-32768"): ModelRate(input_per_1m=0.24, output_per_1m=0.24),
    ("groq", "gemma2-9b-it"): ModelRate(input_per_1m=0.20, output_per_1m=0.20),
    # Local / offline stub
    ("local", "stub"): ZERO_RATE,
}


class CostEstimator:
    """Estimates pre-call upper-bound and post-call exact token costs in USD."""

    def __init__(
        self,
        custom_rates: dict[tuple[str, str], ModelRate] | None = None,
        fallback_rate: ModelRate = DEFAULT_FALLBACK_RATE,
    ) -> None:
        self._rates: dict[tuple[str, str], ModelRate] = dict(BUILTIN_RATES)
        if custom_rates:
            for (provider, model), rate in custom_rates.items():
                self._rates[(provider.strip().lower(), model.strip().lower())] = rate
        self._fallback_rate = fallback_rate

    def resolve_rate(self, provider: str, model: str) -> ModelRate:
        """Look up pricing rate for (provider, model), supporting dated model suffixes."""
        norm_provider = provider.strip().lower()
        norm_model = model.strip().lower()

        if norm_provider == "local":
            return self._rates.get((norm_provider, norm_model), ZERO_RATE)

        direct = self._rates.get((norm_provider, norm_model))
        if direct is not None:
            return direct

        # Match longest known model prefix for dated snapshots such as gpt-4o-2024-08-06
        best_match: ModelRate | None = None
        best_len = -1
        for (cand_provider, cand_model), rate in self._rates.items():
            if (
                cand_provider == norm_provider
                and norm_model.startswith(f"{cand_model}-")
                and len(cand_model) > best_len
            ):
                best_match = rate
                best_len = len(cand_model)

        if best_match is not None:
            return best_match

        return self._fallback_rate

    def estimate_usage_cost(
        self,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> float:
        """Compute exact USD cost from observed prompt and completion token counts."""
        if prompt_tokens < 0 or completion_tokens < 0:
            raise ValueError("Token counts must be non-negative")
        rate = self.resolve_rate(provider, model)
        raw_cost = (
            prompt_tokens * rate.input_per_1m + completion_tokens * rate.output_per_1m
        ) / 1_000_000.0
        return round(raw_cost, 8)

    def estimate_pre_call_cost(
        self,
        provider: str,
        model: str,
        messages: list[ChatMessage],
        max_tokens: int | None = None,
    ) -> float:
        """Estimate conservative minimum/expected request cost prior to dispatch."""
        total_chars = sum(len(msg.content) for msg in messages)
        approx_prompt_tokens = max(1, math.ceil(total_chars / 4)) + (4 * len(messages))
        expected_output_tokens = min(max_tokens if max_tokens is not None else 64, 512)
        return self.estimate_usage_cost(
            provider=provider,
            model=model,
            prompt_tokens=approx_prompt_tokens,
            completion_tokens=expected_output_tokens,
        )
