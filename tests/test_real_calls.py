"""#267: replay(실측)는 로컬 캐시를 읽지 않는다. 캐시가 있어도 없어도 실제 요청 수·llm_calls·CallMeter가 같다.

가짜 공급자: ChatOpenAI._generate를 바꿔 저장소 예제 녹화(sample-data/cache)의 답을 돌려주고 요청 수만 센다.
실제 HTTP·키는 쓰지 않는다.
"""

import shutil

import pytest
from langchain_core.load import dumps
from langchain_core.outputs import ChatResult
from langchain_openai import ChatOpenAI

from eval import run_eval
from reroute.agent import agent
from reroute.agent import config as agent_config
from reroute.agent.agent import make_model as real_make_model
from reroute.agent.cache import SHIPPED_DIR, CacheMiss, FileLLMCache
from reroute.pipeline import runner

# 예제 녹화를 재생할 때 시나리오별 모델 단계 수(#267 재현 숫자)
STEPS = {"S1": 4, "S2": 5, "S4": 5, "S5": 5}


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # runs/cache는 이 폴더 안에만 생긴다
    monkeypatch.setattr(agent, "make_model", real_make_model)
    monkeypatch.setattr(agent_config, "MODEL_SMALL", agent_config.RECORDED_MODEL)
    monkeypatch.setattr(agent_config, "MODEL_LARGE", agent_config.RECORDED_MODEL)
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-key")
    answers = FileLLMCache(tmp_path / "없음", read_only=True)
    sent = []

    def fake_request(self, messages, stop=None, run_manager=None, **kwargs):
        sent.append(1)
        return ChatResult(generations=answers.lookup(dumps(messages), self._get_llm_string(stop=stop, **kwargs)))

    monkeypatch.setattr(ChatOpenAI, "_generate", fake_request)
    return sent


def _calls(res):
    return sum(l["llm_calls"] for l in res["log"])


@pytest.mark.parametrize("sid", list(STEPS))
def test_replay_counts_real_requests_with_or_without_cache(provider, tmp_path, sid):
    cache = tmp_path / "runs" / "cache"
    assert not cache.exists()
    cold = _calls(runner.replay(sid, "replay", tmp_path / "cold"))
    cold_sent = len(provider)

    shutil.copytree(SHIPPED_DIR, cache, dirs_exist_ok=True)  # 이슈 재현: 예제 녹화를 runs/cache에 복사
    provider.clear()
    warm = _calls(runner.replay(sid, "replay", tmp_path / "warm"))

    assert cold == cold_sent == warm == len(provider) == STEPS[sid]


@pytest.mark.parametrize("sid", list(STEPS))
def test_cached_sends_nothing_and_counts_replayed_steps(provider, tmp_path, sid):
    assert _calls(runner.replay(sid, "cached", tmp_path / "out")) == STEPS[sid]
    assert provider == []


def test_eval_meter_matches_real_requests(provider, tmp_path):
    shutil.copytree(SHIPPED_DIR, tmp_path / "runs" / "cache")
    meter = run_eval.CallMeter()
    rows = run_eval.run(list(STEPS), "replay", tmp_path / "out", meter)
    assert [r["llm_calls"] for r in rows] == list(STEPS.values())
    assert meter.total == len(provider) == sum(STEPS.values())
    m = run_eval.manifest(rows, meter, "replay", tmp_path / "out", run_eval.datetime.now(run_eval.UTC), {})
    assert m["paid_llm_calls"] == m["llm_calls"] == 19 and m["replayed_calls"] == 0


def test_eval_cached_is_free_but_shows_replayed_steps(provider, tmp_path):
    meter = run_eval.CallMeter()
    rows = run_eval.run(list(STEPS), "cached", tmp_path / "out", meter)
    m = run_eval.manifest(rows, meter, "cached", tmp_path / "out", run_eval.datetime.now(run_eval.UTC),
                          {"currency": "USD", "models": {}})
    assert provider == [] and m["paid_llm_calls"] == 0 and m["replayed_calls"] == m["llm_calls"] == 19
    assert m["cost_estimate"]["amount"] == 0.0
    assert "유료 0회 · 녹화 재생 19단계" in run_eval.log_row(m, {"sets": {}})


def test_cap_stops_before_the_extra_real_request(provider, tmp_path):
    shutil.copytree(SHIPPED_DIR, tmp_path / "runs" / "cache")
    meter = run_eval.CallMeter(scenario_cap=2)
    (row,) = run_eval.run(["S1"], "replay", tmp_path / "out", meter)
    assert row["status"] == "cap_exceeded" and row["llm_calls"] == meter.total == len(provider) == 2


def test_cache_miss_is_not_counted_as_replayed(provider, tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "FileLLMCache", lambda read_only=False: FileLLMCache(
        tmp_path / "빈", read_only=read_only, shipped_dir=tmp_path / "빈"))
    meter = run_eval.CallMeter()
    (row,) = run_eval.run(["S1"], "cached", tmp_path / "out", meter)
    m = run_eval.manifest([row], meter, "cached", tmp_path / "out", run_eval.datetime.now(run_eval.UTC), {})
    assert row["status"] == "failed" and meter.total >= 1 and m["replayed_calls"] == 0
    # 보고서·실행 기록 문구도 끝까지 재생된 단계(0)로 쓰고, 시도 수는 따로 적는다(#287 리뷰)
    report = {"sets": {}}
    assert "녹화 재생 0단계" in run_eval._calls(m) and f"시도 {meter.total}회" in run_eval._calls(m)
    assert "녹화 재생 0단계" in run_eval.log_row(m, report)
    # 멈춘 시도는 공급자 응답도 아니다: 보고서·실행 기록에 '실제 0'(#287 재리뷰)
    assert row["model_origin"] == m["model_origin"] == {"provider": 0, "cache": 0}
    assert "(실제 0)" in run_eval.log_row(m, report)


def test_cache_miss_mid_scenario_counts_only_replayed_steps(provider, tmp_path, monkeypatch):
    """세 번째 조회에서 녹화가 없으면 재생 2단계, 공급자 응답 0(시도 3회는 상한 집계에만)"""
    real = FileLLMCache.lookup
    seen = []

    def third_missing(self, prompt, llm_string):
        seen.append(1)
        if len(seen) >= 3:
            raise CacheMiss("세 번째 녹화 없음")
        return real(self, prompt, llm_string)

    monkeypatch.setattr(FileLLMCache, "lookup", third_missing)
    meter = run_eval.CallMeter()
    (row,) = run_eval.run(["S1"], "cached", tmp_path / "out", meter)
    m = run_eval.manifest([row], meter, "cached", tmp_path / "out", run_eval.datetime.now(run_eval.UTC), {})
    assert row["status"] == "failed" and provider == [] and meter.total == 3
    assert row["model_origin"] == m["model_origin"] == {"provider": 0, "cache": 2}
    assert m["replayed_calls"] == 2 and "(실제 0)" in run_eval.log_row(m, {"sets": {}})


@pytest.mark.parametrize("small", ["gpt-6-luna", None])
def test_cached_manifest_names_the_recorded_model(monkeypatch, tmp_path, small):
    # .env가 애매한 판단을 Claude로 잡아도 cached 재생은 녹화 모델(make_model과 같은 기준)이다
    monkeypatch.setattr(run_eval.config, "models", lambda: (small, "claude-sonnet-5-5"))
    m = run_eval.manifest([], run_eval.CallMeter(), "cached", tmp_path, run_eval.datetime.now(run_eval.UTC), {})
    assert m["models"] == {"small": agent_config.RECORDED_MODEL, "large": agent_config.RECORDED_MODEL}
    m = run_eval.manifest([], run_eval.CallMeter(), "replay", tmp_path, run_eval.datetime.now(run_eval.UTC), {})
    assert m["models"]["large"] == "claude-sonnet-5-5"
