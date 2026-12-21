"""cached 모드 배포 구조 (#11): 녹화 → 예제 폴더로 옮김 → 로컬 녹화 없이 재생. 실제 모델은 부르지 않는다."""

import json

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from reroute.agent.agent import (
    make_model as real_make_model,  # conftest가 바꿔 끼우기 전 원래 함수
)
from reroute.agent.cache import CacheMiss, FileLLMCache, export_cache
from reroute.pipeline import runner

EVENTS = {"scenarios": [{"scenario_id": "S1", "events": [{"text": "항공편 지연"}],
                         "expected": {"calc": "20:30 도착 + 수하물 20분 = 20:50 공항 출발", "decision": "intervene"}}]}


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setattr("reroute.agent.cache._ROOT", tmp_path)  # 실제 .env를 읽지 않게
    events = tmp_path / "events.json"
    events.write_text(json.dumps(EVENTS, ensure_ascii=False), encoding="utf-8")
    return tmp_path / "runs-cache", tmp_path / "shipped", events


def record(local, answer):
    model = GenericFakeChatModel(messages=iter([AIMessage(content=answer)]), cache=FileLLMCache(local))
    model.invoke("S1 질문")


def replayer(local, shipped):
    # 줄 답이 없는 모델: 기록 밖으로 나가 실제 호출을 하면 StopIteration이 나서 테스트가 실패한다
    return GenericFakeChatModel(messages=iter([]), cache=FileLLMCache(local, read_only=True, shipped_dir=shipped))


def test_export_then_replay_without_local_cache(dirs):
    local, shipped, events = dirs
    record(local, "intervene: 택시 대안")
    assert len(export_cache(local, shipped, events)) == 1

    fresh_clone = local.parent / "없는-runs-cache"
    model = replayer(fresh_clone, shipped)
    assert model.invoke("S1 질문").content == "intervene: 택시 대안"
    with pytest.raises(CacheMiss):  # 입력이 달라지면 유료 호출 없이 멈춤
        model.invoke("S1 질문(예산 변경)")


def test_local_recording_wins_over_shipped(dirs):
    local, shipped, events = dirs
    record(local, "예제 답")
    export_cache(local, shipped, events)
    for f in local.glob("*.json"):
        f.unlink()
    record(local, "새 녹화")
    assert replayer(local, shipped).invoke("S1 질문").content == "새 녹화"


def test_replay_mode_ignores_shipped(dirs):
    local, shipped, events = dirs
    record(local, "예제 답")
    export_cache(local, shipped, events)
    model = GenericFakeChatModel(messages=iter([AIMessage(content="실제 답")]), cache=FileLLMCache(local.parent / "빈", shipped_dir=shipped))
    assert model.invoke("S1 질문").content == "실제 답"


@pytest.mark.parametrize("leak", ["sk-proj-abcdefghijklmnopqrstuv", "lsv2_pt_abcdefghijklmnopqrstuv"])
def test_export_refuses_key_pattern(dirs, leak):
    local, shipped, events = dirs
    record(local, f"키는 {leak}")
    with pytest.raises(ValueError, match="API 키"):
        export_cache(local, shipped, events)
    assert not shipped.exists()


def test_export_refuses_env_value(dirs, monkeypatch):
    local, shipped, events = dirs
    monkeypatch.setenv("SLACK_BOT_TOKEN", "my-private-token-value")
    record(local, "토큰 my-private-token-value")
    with pytest.raises(ValueError, match="환경변수"):
        export_cache(local, shipped, events)


def test_export_refuses_answer_sentence_but_allows_decision_words(dirs):
    local, shipped, events = dirs
    record(local, "intervene")  # 짧은 결정값은 모델의 정상 답이라 통과
    export_cache(local, shipped, events)
    record(local.parent / "두번째", "계산: 20:30 도착 + 수하물 20분 = 20:50 공항 출발")
    with pytest.raises(ValueError, match="평가 정답"):
        export_cache(local.parent / "두번째", shipped, events)


def test_cached_run_log_says_cached(tmp_path):
    out = runner.replay("S1", "cached", tmp_path)
    assert {line["mode"] for line in out["log"]} == {"cached"}


def test_export_allows_key_shape_only_inside_encrypted_reasoning(dirs):
    # 암호화된 추론 덩어리는 우연히 sk-로 시작하는 구간이 생긴다(재녹화에서 실제로 나옴). 그 밖의 키 모양은 계속 막는다
    local, shipped, events = dirs
    model = GenericFakeChatModel(messages=iter([AIMessage(content=[
        {"type": "reasoning", "encrypted_content": "gAAA" + "sk-" + "a" * 40}, {"type": "text", "text": "답"}])]),
        cache=FileLLMCache(local))
    model.invoke("S1 질문")
    assert len(export_cache(local, shipped, events)) == 1


def test_cached_always_replays_with_the_recorded_model(monkeypatch):
    # .env의 애매한 판단 모델(예: Claude)로 녹화를 찾으면 키가 있는 환경에서만 CacheMiss가 난다
    from reroute.agent import agent, config

    monkeypatch.setattr(config, "MODEL_LARGE", "claude-sonnet-5-5")
    monkeypatch.setattr(agent, "_chat_model", lambda name, **kw: name)
    assert real_make_model("cached", ambiguous=True) == config.RECORDED_MODEL
    assert real_make_model("replay", ambiguous=True) == "claude-sonnet-5-5"


def test_replayed_answers_are_counted(tmp_path, monkeypatch):
    """#268: 기록에서 꺼낸 응답만 센다. 처음 녹화한 응답(실제 호출)은 세지 않는다."""
    from reroute.agent import cache

    monkeypatch.setitem(cache.ORIGIN, "cache", 0)
    local, shipped = tmp_path / "local", tmp_path / "shipped"
    record(local, "녹화")
    assert cache.ORIGIN["cache"] == 0
    replayer(local, shipped).invoke("S1 질문")
    assert cache.ORIGIN["cache"] == 1
