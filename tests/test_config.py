"""#22 실행 모드 결정. 모델 호출 없음."""

import pytest

from reroute.config import ModeError, resolve_mode


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("REROUTE_MODE", raising=False)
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
