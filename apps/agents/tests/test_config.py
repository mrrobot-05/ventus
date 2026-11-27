"""Tests for provider selection, key discovery, and model defaults."""

from django.test import SimpleTestCase, override_settings

from apps.agents.config import (
    DEFAULT_MODELS,
    api_key_for,
    get_provider,
    is_configured,
    provider_status,
    resolve_model,
    resolve_provider_name,
)
from apps.agents.types import ProviderNotConfigured


def settings_for(**overrides):
    """Build override settings with every provider key cleared by default."""
    return {
        "LLM_PROVIDER": "auto",
        "LLM_MODEL": "",
        "GEMINI_API_KEY": "",
        "GOOGLE_API_KEY": "",
        "OPENAI_API_KEY": "",
        "OPENROUTER_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        **overrides,
    }


class ProviderResolutionTests(SimpleTestCase):
    @override_settings(**settings_for(GEMINI_API_KEY="gemini-test-key"))
    def test_auto_picks_gemini_when_only_gemini_key_set(self):
        self.assertEqual(resolve_provider_name(), "gemini")
        self.assertEqual(resolve_provider_name("  Gemini  "), "gemini")
        self.assertEqual(api_key_for("gemini"), "gemini-test-key")
        self.assertIsNone(api_key_for("openai"))

    @override_settings(**settings_for(OPENAI_API_KEY="openai-test-key"))
    def test_auto_falls_back_to_openai_when_only_openai_key_set(self):
        self.assertEqual(resolve_provider_name(), "openai")
        self.assertFalse(is_configured("gemini"))
        self.assertTrue(is_configured("openai"))

    @override_settings(**settings_for(GOOGLE_API_KEY="google-test-key"))
    def test_google_api_key_satisfies_gemini(self):
        self.assertTrue(is_configured("gemini"))
        self.assertEqual(api_key_for("gemini"), "google-test-key")
        self.assertEqual(resolve_provider_name(), "gemini")

    @override_settings(**settings_for(OPENROUTER_API_KEY="openrouter-test-key"))
    def test_auto_falls_back_to_openrouter_when_only_openrouter_key_set(self):
        self.assertEqual(resolve_provider_name(), "openrouter")
        self.assertFalse(is_configured("gemini"))
        self.assertFalse(is_configured("openai"))
        self.assertTrue(is_configured("openrouter"))
        self.assertEqual(api_key_for("openrouter"), "openrouter-test-key")

    @override_settings(
        **settings_for(
            OPENROUTER_API_KEY="openrouter-test-key",
            OPENROUTER_BASE_URL="https://router.example.test/api/v1",
        )
    )
    def test_explicit_openrouter_selection_builds_provider_with_base_url(self):
        provider = get_provider("  OpenRouter  ")
        try:
            self.assertEqual(provider.name, "openrouter")
            self.assertEqual(provider.base_url, "https://router.example.test/api/v1")
            self.assertEqual(provider.model, DEFAULT_MODELS["openrouter"])
        finally:
            provider.close()

    @override_settings(**settings_for(GEMINI_API_KEY="gemini-test-key"))
    def test_explicit_provider_without_key_raises_naming_env_var(self):
        with self.assertRaises(ProviderNotConfigured) as caught:
            get_provider("openai")
        self.assertIn("OPENAI_API_KEY", str(caught.exception))

    @override_settings(
        **settings_for(
            OPENAI_API_KEY="openai-test-key",
            OPENAI_BASE_URL="https://llm.example.test/v1",
        )
    )
    def test_get_provider_passes_openai_base_url_setting(self):
        provider = get_provider("openai")
        try:
            self.assertEqual(provider.base_url, "https://llm.example.test/v1")
        finally:
            provider.close()

    @override_settings(**settings_for(GEMINI_API_KEY="gemini-test-key"))
    def test_unknown_provider_message_lists_supported_names(self):
        with self.assertRaises(ProviderNotConfigured) as caught:
            resolve_provider_name("mystery")
        message = str(caught.exception)
        for name in DEFAULT_MODELS:
            with self.subTest(name=name):
                self.assertIn(name, message)

    @override_settings(**settings_for(LLM_MODEL="my-custom-model"))
    def test_llm_model_setting_overrides_default(self):
        self.assertEqual(resolve_model("openai"), "my-custom-model")
        self.assertEqual(resolve_model("openrouter"), "my-custom-model")
        self.assertEqual(resolve_model("openai", "explicit-model"), "explicit-model")

    @override_settings(**settings_for())
    def test_default_model_used_when_llm_model_empty(self):
        self.assertEqual(DEFAULT_MODELS["gemini"], "gemini-3.5-flash")
        for name, model in DEFAULT_MODELS.items():
            with self.subTest(name=name):
                self.assertEqual(resolve_model(name), model)

    @override_settings(**settings_for(GEMINI_API_KEY="gemini-test-key"))
    def test_provider_status_marks_selected_and_configured(self):
        statuses = provider_status()
        self.assertEqual(
            [status["name"] for status in statuses],
            ["gemini", "openai", "openrouter", "anthropic"],
        )
        by_name = {status["name"]: status for status in statuses}
        self.assertTrue(by_name["gemini"]["configured"])
        self.assertTrue(by_name["gemini"]["selected"])
        self.assertEqual(by_name["gemini"]["model"], DEFAULT_MODELS["gemini"])
        self.assertFalse(by_name["openai"]["configured"])
        self.assertFalse(by_name["openai"]["selected"])
        self.assertFalse(by_name["openrouter"]["configured"])
        self.assertFalse(by_name["openrouter"]["selected"])
        self.assertEqual(by_name["openrouter"]["label"], "OpenRouter")
        self.assertFalse(by_name["anthropic"]["configured"])
        self.assertEqual(by_name["anthropic"]["label"], "Anthropic")

    @override_settings(**settings_for())
    def test_provider_status_without_keys_does_not_raise(self):
        statuses = provider_status()
        self.assertEqual(len(statuses), 4)
        for status in statuses:
            with self.subTest(name=status["name"]):
                self.assertFalse(status["configured"])
                self.assertFalse(status["selected"])

    @override_settings(**settings_for())
    def test_auto_without_keys_raises_helpful_error(self):
        with self.assertRaises(ProviderNotConfigured) as caught:
            resolve_provider_name()
        message = str(caught.exception)
        for token in (
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "OPENAI_API_KEY",
            "OPENROUTER_API_KEY",
            "ANTHROPIC_API_KEY",
            ".env",
            "LLM_PROVIDER",
        ):
            with self.subTest(token=token):
                self.assertIn(token, message)
