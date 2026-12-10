"""Provider/model target parsing helpers."""

from __future__ import annotations

from routevault.models import ProviderTarget


def infer_provider_for_model(model: str) -> str:
    """Infer default provider name from a bare model identifier."""
    lower = model.strip().lower()
    if lower.startswith(("claude-",)):
        return "anthropic"
    if lower.startswith(("llama-", "mixtral-", "gemma")):
        return "groq"
    if lower == "stub":
        return "local"
    return "openai"


def parse_model_or_target(spec: str, default_timeout: float = 15.0) -> ProviderTarget:
    """Parse 'provider/model' or bare 'model' into a ProviderTarget."""
    cleaned = spec.strip()
    if "/" in cleaned:
        return ProviderTarget.parse(cleaned, default_timeout=default_timeout)
    provider = infer_provider_for_model(cleaned)
    return ProviderTarget(provider=provider, model=cleaned, timeout_seconds=default_timeout)
