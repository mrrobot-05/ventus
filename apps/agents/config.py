"""Provider selection and configuration helpers."""

from __future__ import annotations

from django.conf import settings

from apps.agents.types import ProviderNotConfigured

DEFAULT_MODELS = {
    "gemini": "gemini-3.5-flash",
    "openai": "gpt-6.2-sol",
    "openrouter": "scaledown/toolcall:free",
    "anthropic": "claude-haiku-5-5",
}
PROVIDER_ORDER = ("gemini", "openai", "openrouter", "anthropic")
API_KEY_SETTINGS = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openai": ("OPENAI_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
}
PROVIDER_LABELS = {
    "gemini": "Google Gemini",
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "anthropic": "Anthropic",
}


def api_key_for(name: str) -> str | None:
    """Return the first non-empty API key setting for a provider."""
    for setting_name in API_KEY_SETTINGS[name]:
        value = getattr(settings, setting_name, "")
        if value and str(value).strip():
            return str(value).strip()
    return None


def is_configured(name: str) -> bool:
    """Report whether a provider has a usable API key."""
    return api_key_for(name) is not None


def resolve_provider_name(configured: str | None = None) -> str:
    """Resolve an explicit, configured, or auto-detected provider name."""
    raw = configured or getattr(settings, "LLM_PROVIDER", "auto") or "auto"
    name = str(raw).strip().lower()
    if name in {"auto", ""}:
        for candidate in PROVIDER_ORDER:
            if is_configured(candidate):
                return candidate
        env_vars = ", ".join(
            sorted({key for keys in API_KEY_SETTINGS.values() for key in keys}),
        )
        raise ProviderNotConfigured(
            "No LLM provider is configured. Set one of the API key environment "
            f"variables ({env_vars}) in your .env file, or set LLM_PROVIDER explicitly."
        )
    if name not in API_KEY_SETTINGS:
        supported = ", ".join(PROVIDER_ORDER)
        raise ProviderNotConfigured(
            f"Unknown LLM provider {name!r}. Supported providers: {supported}."
        )
    return name


def resolve_model(name: str, model: str | None = None) -> str:
    """Return an explicit model, the configured model, or the provider default."""
    return model or getattr(settings, "LLM_MODEL", "") or DEFAULT_MODELS[name]


def get_provider(name: str | None = None):
    """Build a provider instance for the selected (or auto-detected) provider."""
    resolved = resolve_provider_name(name)
    if not is_configured(resolved):
        env_vars = ", ".join(API_KEY_SETTINGS[resolved])
        raise ProviderNotConfigured(
            f"LLM provider {resolved!r} is not configured. Set {env_vars} in your "
            ".env file, or choose a configured provider with LLM_PROVIDER."
        )

    # Imported lazily so configuration remains usable before providers exist.
    from apps.agents.providers import create_provider

    if resolved == "openai":
        base_url = settings.OPENAI_BASE_URL
    elif resolved == "openrouter":
        base_url = settings.OPENROUTER_BASE_URL
    else:
        base_url = None
    return create_provider(
        resolved,
        model=resolve_model(resolved),
        api_key=api_key_for(resolved),
        base_url=base_url,
    )


def provider_status() -> list[dict]:
    """Summarize each provider without raising when nothing is configured."""
    try:
        selected = resolve_provider_name()
    except ProviderNotConfigured:
        selected = None
    return [
        {
            "name": candidate,
            "label": PROVIDER_LABELS[candidate],
            "configured": is_configured(candidate),
            "model": resolve_model(candidate),
            "selected": candidate == selected,
        }
        for candidate in PROVIDER_ORDER
    ]
