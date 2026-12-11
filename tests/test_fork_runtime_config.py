"""Fork milestone 1: configurable LLM timeouts and the Ollama context cap."""

import pytest

import src.constants as constants
import src.llm_core as llm_core
import src.model_context as model_context


# --- _env_number -----------------------------------------------------------

def test_env_number_unset_and_blank_use_default(monkeypatch):
    monkeypatch.delenv("ODY_TEST_NUM", raising=False)
    assert constants._env_number("ODY_TEST_NUM", 30) == 30
    monkeypatch.setenv("ODY_TEST_NUM", "  ")
    assert constants._env_number("ODY_TEST_NUM", 30) == 30


def test_env_number_parses_value(monkeypatch):
    monkeypatch.setenv("ODY_TEST_NUM", "180")
    assert constants._env_number("ODY_TEST_NUM", 30) == 180.0
    assert constants._env_number("ODY_TEST_NUM", 0, cast=int) == 180


@pytest.mark.parametrize("raw", ["abc", "-1", "1.5x"])
def test_env_number_rejects_invalid(monkeypatch, raw):
    monkeypatch.setenv("ODY_TEST_NUM", raw)
    with pytest.raises(ValueError, match="ODY_TEST_NUM"):
        constants._env_number("ODY_TEST_NUM", 30)


def test_defaults_match_upstream():
    # With no env set the fork must behave exactly like upstream.
    assert llm_core.LLMConfig.DEFAULT_TIMEOUT == constants.LLM_DEFAULT_TIMEOUT
    assert llm_core.LLMConfig.STREAM_TIMEOUT == constants.LLM_STREAM_TIMEOUT


# --- local timeout floor ---------------------------------------------------

def test_floor_disabled_keeps_caller_timeout(monkeypatch):
    monkeypatch.setattr(llm_core, "LOCAL_LLM_MIN_TIMEOUT", 0)
    t = llm_core._call_timeout(15, "http://localhost:11434/api/chat")
    assert t.read == 15.0


def test_floor_raises_short_local_timeouts(monkeypatch):
    monkeypatch.setattr(llm_core, "LOCAL_LLM_MIN_TIMEOUT", 180)
    assert llm_core._call_timeout(15, "http://localhost:11434/api/chat").read == 180.0
    assert llm_core._stream_timeout(60, "http://127.0.0.1:11434/v1").read == 180.0


def test_floor_never_lowers_a_longer_timeout(monkeypatch):
    monkeypatch.setattr(llm_core, "LOCAL_LLM_MIN_TIMEOUT", 180)
    assert llm_core._stream_timeout(300, "http://localhost:11434/v1").read == 300.0


def test_floor_skips_hosted_endpoints(monkeypatch):
    monkeypatch.setattr(llm_core, "LOCAL_LLM_MIN_TIMEOUT", 180)
    t = llm_core._call_timeout(15, "https://api.openai.com/v1/chat/completions")
    assert t.read == 15.0


def test_floor_without_url_is_unchanged(monkeypatch):
    monkeypatch.setattr(llm_core, "LOCAL_LLM_MIN_TIMEOUT", 180)
    assert llm_core._call_timeout(15).read == 15.0


# --- Ollama context cap ----------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("http://localhost:11434/api/chat", True),
    ("http://127.0.0.1:11434/v1", True),
    ("http://host.docker.internal:11434/v1", True),
    ("http://localhost:8000/v1", False),
    ("https://ollama.com/api", False),
])
def test_is_local_ollama_endpoint(url, expected):
    assert model_context._is_local_ollama_endpoint(url) is expected


def test_cap_disabled_is_passthrough(monkeypatch):
    monkeypatch.setattr(constants, "OLLAMA_NUM_CTX_CAP", 0)
    assert model_context._apply_ollama_num_ctx_cap(
        "http://localhost:11434/v1", 131072, True) == (131072, True)


def test_cap_clamps_large_window(monkeypatch):
    monkeypatch.setattr(constants, "OLLAMA_NUM_CTX_CAP", 16384)
    assert model_context._apply_ollama_num_ctx_cap(
        "http://localhost:11434/v1", 131072, True) == (16384, True)


def test_cap_keeps_smaller_known_window(monkeypatch):
    monkeypatch.setattr(constants, "OLLAMA_NUM_CTX_CAP", 16384)
    assert model_context._apply_ollama_num_ctx_cap(
        "http://localhost:11434/v1", 8192, True) == (8192, True)


def test_cap_replaces_unknown_window(monkeypatch):
    monkeypatch.setattr(constants, "OLLAMA_NUM_CTX_CAP", 16384)
    assert model_context._apply_ollama_num_ctx_cap(
        "http://localhost:11434/v1", model_context.DEFAULT_CONTEXT, False) == (16384, True)


def test_cap_ignores_non_ollama(monkeypatch):
    monkeypatch.setattr(constants, "OLLAMA_NUM_CTX_CAP", 16384)
    assert model_context._apply_ollama_num_ctx_cap(
        "http://localhost:8000/v1", 131072, True) == (131072, True)


def test_cap_flows_into_native_payload(monkeypatch):
    monkeypatch.setattr(constants, "OLLAMA_NUM_CTX_CAP", 16384)
    ctx, _ = model_context._apply_ollama_num_ctx_cap(
        "http://localhost:11434/api/chat", 131072, True)
    payload = llm_core._build_ollama_payload(
        "qwen3:14b", [{"role": "user", "content": "hi"}], 0.7, 512, num_ctx=ctx)
    assert payload["options"]["num_ctx"] == 16384


# --- first-token watchdog --------------------------------------------------

def test_first_token_watchdog_honours_local_floor(monkeypatch):
    monkeypatch.delenv("ODYSSEUS_FIRST_TOKEN_TIMEOUT", raising=False)
    monkeypatch.setattr(llm_core, "LOCAL_LLM_MIN_TIMEOUT", 0)
    assert llm_core._first_token_timeout("http://localhost:11434/v1", 300) == 60.0
    monkeypatch.setattr(llm_core, "LOCAL_LLM_MIN_TIMEOUT", 180)
    assert llm_core._first_token_timeout("http://localhost:11434/v1", 300) == 180.0
    # A short caller stream timeout is raised by the floor as well, as the read timeout is.
    assert llm_core._first_token_timeout("http://localhost:11434/v1", 120) == 180.0



def test_first_token_watchdog_floor_skips_hosted(monkeypatch):
    monkeypatch.delenv("ODYSSEUS_FIRST_TOKEN_TIMEOUT", raising=False)
    monkeypatch.setattr(llm_core, "LOCAL_LLM_MIN_TIMEOUT", 180)
    assert llm_core._first_token_timeout("https://api.openai.com/v1", 300) == 0.0
