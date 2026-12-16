"""#22 실행 모드 결정. 모델 호출 없음."""

import pytest

from reroute.config import ModeError, key_env, models, resolve_mode


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "REROUTE_MODE", "LLM_MODEL", "LLM_MODEL_SMALL", "LLM_MODEL_LARGE",
                "OPENAI_MODEL", "OPENAI_MODEL_SMALL", "OPENAI_MODEL_LARGE"):
        monkeypatch.delenv(key, raising=False)  # 각자 .env의 모델 이름에 결과가 흔들리지 않게
    return monkeypatch


def test_default_is_replay_with_key(clean_env):
    clean_env.setenv("OPENAI_API_KEY", "test")
    assert resolve_mode()[:2] == ("replay", "replay")


def test_no_key_falls_back_to_cached():
    choice = resolve_mode("replay")
    assert (choice.requested, choice.mode) == ("replay", "cached")
    assert "cached" in choice.note


def test_cached_stays_cached_with_key(clean_env):
    clean_env.setenv("OPENAI_API_KEY", "test")
    assert resolve_mode("cached").mode == "cached"


def test_flag_beats_env(clean_env):
    clean_env.setenv("REROUTE_MODE", "cached")
    clean_env.setenv("OPENAI_API_KEY", "test")
    assert resolve_mode().mode == "cached"
    assert resolve_mode("replay").mode == "replay"


@pytest.mark.parametrize("mode", ["live", "offline"])
def test_live_and_unknown_stop(mode):
    with pytest.raises(ModeError):
        resolve_mode(mode)


# --- OpenAI·Claude 둘 다 (모델 이름으로 회사를 고름) ---

@pytest.mark.parametrize("model,key", [("claude-sonnet-5-5", "ANTHROPIC_API_KEY"), ("gpt-6-luna", "OPENAI_API_KEY"),
                                       (None, "OPENAI_API_KEY")])
def test_company_from_model_name(model, key):
    assert key_env(model) == key


def test_new_names_win_and_old_names_still_work(clean_env):
    clean_env.setenv("OPENAI_MODEL", "gpt-old")
    assert models() == ("gpt-old", "gpt-old")
    clean_env.setenv("LLM_MODEL", "claude-sonnet-5-5")
    clean_env.setenv("LLM_MODEL_SMALL", "gpt-small")
    assert models() == ("gpt-small", "claude-sonnet-5-5")


def test_claude_model_needs_claude_key(clean_env):
    clean_env.setenv("LLM_MODEL", "claude-sonnet-5-5")
    clean_env.setenv("OPENAI_API_KEY", "test")  # 다른 회사 키만 있으면 유료로 돌지 않는다
    choice = resolve_mode("replay")
    assert choice.mode == "cached" and "ANTHROPIC_API_KEY" in choice.note
    clean_env.setenv("ANTHROPIC_API_KEY", "test")
    assert resolve_mode("replay").mode == "replay"


def test_mixed_models_need_both_keys(clean_env):
    clean_env.setenv("LLM_MODEL_SMALL", "gpt-small")
    clean_env.setenv("LLM_MODEL_LARGE", "claude-sonnet-5-5")
    clean_env.setenv("ANTHROPIC_API_KEY", "test")
    assert "OPENAI_API_KEY" in resolve_mode("replay").note
