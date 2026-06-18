"""Tests for OpenAI-related application configuration."""
from __future__ import annotations

import pytest

from app.config import Settings


@pytest.fixture(autouse=True)
def _clear_openai_env(monkeypatch):
    """Isolate from any real environment / .env during these tests."""
    for k in (
        "OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_REASONING_EFFORT", "AGENT_PROVIDER",
        "OPENAI_REQUEST_TIMEOUT_SECONDS", "OPENAI_MAX_TOOL_ROUNDS",
        "OPENAI_MAX_OUTPUT_TOKENS", "OPENAI_MAX_HISTORY_MESSAGES", "OPENAI_STORE",
        "OPENAI_BASE_URL",
    ):
        monkeypatch.delenv(k, raising=False)
    # Prevent a developer's local .env from leaking into the assertions.
    import app.config as cfg
    monkeypatch.setattr(cfg, "_load_dotenv_once", lambda: None)


class TestDefaults:
    def test_defaults_are_sensible(self):
        s = Settings()
        assert s.agent_provider == "openai"
        assert s.openai_model == "gpt-5.4-mini"
        assert s.openai_store is False
        assert s.openai_max_tool_rounds >= 1

    def test_from_env_reads_values(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-123")
        monkeypatch.setenv("OPENAI_MODEL", "gpt-5.5")
        monkeypatch.setenv("OPENAI_MAX_TOOL_ROUNDS", "5")
        monkeypatch.setenv("OPENAI_STORE", "true")
        s = Settings.from_env()
        assert s.openai_api_key == "sk-test-123"
        assert s.openai_model == "gpt-5.5"
        assert s.openai_max_tool_rounds == 5
        assert s.openai_store is True
        assert s.agent_ready is True


class TestReadiness:
    def test_missing_key_is_not_ready(self, monkeypatch):
        s = Settings.from_env()
        assert s.agent_ready is False
        assert s.agent_not_ready_reason() == "missing_api_key"

    def test_present_key_is_ready(self):
        s = Settings(openai_api_key="sk-abc")
        assert s.agent_ready is True
        assert s.agent_not_ready_reason() is None

    def test_unsupported_provider_not_ready(self):
        s = Settings(agent_provider="acme", openai_api_key="sk-abc")
        assert s.agent_ready is False
        assert s.agent_not_ready_reason() == "unsupported_provider"

    def test_blank_reasoning_effort_becomes_none(self, monkeypatch):
        monkeypatch.setenv("OPENAI_REASONING_EFFORT", "   ")
        s = Settings.from_env()
        assert s.openai_reasoning_effort is None


class TestValidation:
    def test_zero_timeout_rejected(self):
        with pytest.raises(ValueError):
            Settings(openai_request_timeout_seconds=0).validate()

    def test_zero_rounds_rejected(self):
        with pytest.raises(ValueError):
            Settings(openai_max_tool_rounds=0).validate()

    def test_empty_model_rejected(self):
        with pytest.raises(ValueError):
            Settings(openai_model="").validate()

    def test_bad_numeric_env_raises_clear_error(self, monkeypatch):
        monkeypatch.setenv("OPENAI_MAX_TOOL_ROUNDS", "not-a-number")
        with pytest.raises(ValueError):
            Settings.from_env()


class TestSecretSafety:
    def test_api_key_not_in_repr(self):
        s = Settings(openai_api_key="sk-super-secret-XYZ")
        assert "sk-super-secret-XYZ" not in repr(s)

    def test_api_key_not_in_safe_dict(self):
        s = Settings(openai_api_key="sk-super-secret-XYZ")
        d = s.safe_dict()
        assert "sk-super-secret-XYZ" not in str(d)
        assert d["openai_api_key_set"] is True

    def test_safe_dict_reports_model_and_provider(self):
        s = Settings(openai_api_key="sk-x", openai_model="gpt-5.5")
        d = s.safe_dict()
        assert d["openai_model"] == "gpt-5.5"
        assert d["agent_provider"] == "openai"
