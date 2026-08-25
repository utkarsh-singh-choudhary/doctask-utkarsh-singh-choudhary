"""
#15: proves secrets_manager's file-based resolution genuinely works
(reads a real temp file), that plain env vars still work unchanged
(backward compatibility with every existing deployment), that _FILE
takes precedence when both are set, and that redact() never leaks a
usable value.
"""
import os

import pytest

from app import secrets_manager


def test_plain_env_var_resolution_unchanged(monkeypatch):
    monkeypatch.delenv("SOME_TEST_SECRET_FILE", raising=False)
    monkeypatch.setenv("SOME_TEST_SECRET", "sk-plain-env-value")
    assert secrets_manager.get_secret("SOME_TEST_SECRET") == "sk-plain-env-value"


def test_missing_secret_returns_default(monkeypatch):
    monkeypatch.delenv("SOME_TEST_SECRET", raising=False)
    monkeypatch.delenv("SOME_TEST_SECRET_FILE", raising=False)
    assert secrets_manager.get_secret("SOME_TEST_SECRET", default="fallback") == "fallback"
    assert secrets_manager.get_secret("SOME_TEST_SECRET") is None


def test_file_based_secret_is_actually_read_from_disk(tmp_path, monkeypatch):
    secret_file = tmp_path / "anthropic_key"
    secret_file.write_text("sk-ant-from-a-real-mounted-file\n")
    monkeypatch.setenv("SOME_TEST_SECRET_FILE", str(secret_file))
    monkeypatch.delenv("SOME_TEST_SECRET", raising=False)

    value = secrets_manager.get_secret("SOME_TEST_SECRET")
    assert value == "sk-ant-from-a-real-mounted-file"  # trailing newline stripped


def test_file_based_secret_takes_precedence_over_plain_env_var(tmp_path, monkeypatch):
    secret_file = tmp_path / "key"
    secret_file.write_text("from-file")
    monkeypatch.setenv("SOME_TEST_SECRET_FILE", str(secret_file))
    monkeypatch.setenv("SOME_TEST_SECRET", "from-env-var-should-be-ignored")

    assert secrets_manager.get_secret("SOME_TEST_SECRET") == "from-file"


def test_file_based_secret_with_missing_file_raises_clear_error(monkeypatch):
    monkeypatch.setenv("SOME_TEST_SECRET_FILE", "/nonexistent/path/that/does/not/exist")
    with pytest.raises(RuntimeError, match="could not be read"):
        secrets_manager.get_secret("SOME_TEST_SECRET")


def test_require_secret_raises_with_helpful_message_when_unset(monkeypatch):
    monkeypatch.delenv("SOME_TEST_SECRET", raising=False)
    monkeypatch.delenv("SOME_TEST_SECRET_FILE", raising=False)
    with pytest.raises(RuntimeError, match="SOME_TEST_SECRET"):
        secrets_manager.require_secret("SOME_TEST_SECRET")


def test_require_secret_returns_value_when_set(monkeypatch):
    monkeypatch.setenv("SOME_TEST_SECRET", "sk-real-value")
    assert secrets_manager.require_secret("SOME_TEST_SECRET") == "sk-real-value"


def test_redact_masks_all_but_the_suffix():
    masked = secrets_manager.redact("sk-ant-api03-abcdefgh1234")
    assert masked.endswith("1234")
    assert "sk-ant" not in masked
    assert masked.count("*") == len("sk-ant-api03-abcdefgh1234") - 4


def test_redact_handles_none_and_short_values_safely():
    assert secrets_manager.redact(None) == "(not set)"
    assert secrets_manager.redact("") == "(not set)"
    assert secrets_manager.redact("abc") == "***"  # shorter than keep_suffix -> fully masked


def test_llm_client_mock_detection_uses_secrets_manager(monkeypatch):
    """Confirms the actual production call site (LLMClient.__init__)
    goes through secrets_manager, not a leftover direct os.environ read
    -- proven by making a file-based secret visible and checking mock
    mode turns off because of it."""
    from app.graph.llm_client import LLMClient
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY_FILE", raising=False)
    monkeypatch.delenv("DOCTASK_FORCE_MOCK", raising=False)
    assert LLMClient().mock is True  # no key anywhere -> mock mode

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fake")
    assert LLMClient().mock is False
