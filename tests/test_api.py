"""localhost 서버(#110). conftest의 가짜 모델만 쓴다: 유료 호출 0회."""

import pytest
from fastapi.testclient import TestClient

from reroute.agent import tools_read
from reroute.agent.agent import make_model as real_make_model
from reroute.api import app


@pytest.fixture
def client():
    c = TestClient(app)
    assert c.post("/reset", json={"scenario_id": "S1"}).status_code == 200
    return c


def test_trip_has_pending_proposal(client):
    trip = client.get("/trip").json()
    assert trip["scenario_id"] == "S1" and trip["trip_id"] == "TRIP-JEJU-01"
    assert trip["proposals"] == [{"proposal_id": "PRP-EVT-101", "alternative_id": "ALT-TAXI",
                                  "status": "pending_approval", "source_event_id": "EVT-101",
                                  "rental_item_ids": ["CAR-1"]}]
    step = trip["steps"][0]
    assert (step["after_event"], step["decision"]) == ("EVT-101", "intervene")
    taxi = next(a for a in step["shown"]["alternatives"] if a["id"] == "ALT-TAXI")
    assert (taxi["cost"], taxi["arrive"], taxi["pass"]) == (42000, "2027-05-24T21:40:00+09:00", True)


def test_approve_once(client):
    r = client.post("/approve", json={})
    assert r.status_code == 200 and r.json()["decision"] == "apply_approved"
    trip = r.json()["trip"]
    assert trip["proposals"][0]["status"] == "approved"
    car = next(i for i in trip["items"] if i["id"] == "CAR-1")
    assert car["vendor_status"] == "waiting"
    again = client.post("/approve")
    assert again.status_code == 409 and again.json()["reason"] == "이미 적용된 승인"


def test_reject_records_preference(client):
    r = client.post("/reject", json={"reason": "cost_over", "chosen_instead": "ALT-LIMO"})
    assert r.status_code == 200 and r.json()["decision"] == "record_rejection"
    trip = r.json()["trip"]
    assert trip["proposals"][0]["status"] == "rejected"
    (row,) = trip["preferences_log"]
    assert (row["proposal_id"], row["reason"], row["chosen"], row["count"]) == ("PRP-EVT-101", "cost_over", "ALT-LIMO", 1)


def test_reject_bad_input(client):
    assert client.post("/reject", json={"reason": "모름"}).status_code == 422
    r = client.post("/reject", json={"reason": "cost_over", "chosen_instead": "ALT-TAXI"})  # 거절한 대안을 다시 고름
    assert r.status_code == 409
    assert r.json()["trip"]["proposals"][0]["status"] == "pending_approval"


def test_reset_clears_history(client):
    client.post("/reject", json={"reason": "cost_over", "chosen_instead": "ALT-LIMO"})
    client.post("/approve")
    assert client.get("/trip").json()["preferences_log"]  # 거절 이력이 쌓인 상태에서
    trip = client.post("/reset").json()
    assert trip["preferences_log"] == [] and [s["after_event"] for s in trip["steps"]] == ["EVT-101"]
    assert trip["proposals"][0]["status"] == "pending_approval"
    assert not any(k.startswith("api-") for k in tools_read._RECORDS)
    assert client.post("/approve").json()["decision"] == "apply_approved"  # 이전 거절이 섞이지 않음


def test_reset_other_scenario(client):
    s1_records = set(tools_read._RECORDS)
    assert client.post("/reset", json={"scenario_id": "S6"}).json()["scenario_id"] == "S6"
    assert set(tools_read._RECORDS) != s1_records
    client.post("/reset")
    assert set(tools_read._RECORDS) == s1_records  # 다른 여행 원문이 남지 않음
    assert client.post("/reset", json={"scenario_id": "S99"}).status_code == 404



def test_double_approve_applies_once(client, monkeypatch):
    """승인 버튼을 거의 동시에 두 번 눌러도 한 번만 적용된다(재확인과 상태 변경 사이에 끼어들기 방지)."""
    from concurrent.futures import ThreadPoolExecutor
    from time import sleep

    from reroute.pipeline import state as st

    move = st.move
    monkeypatch.setattr(st, "move", lambda *a: (sleep(0.2), move(*a))[1])
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(r.status_code for r in pool.map(lambda _: client.post("/approve"), range(2)))
    assert codes == [200, 409]


def test_failed_reset_keeps_previous_trip(client, monkeypatch):
    from reroute.agent import agent

    before, records = client.get("/trip").json(), dict(tools_read._RECORDS)

    def boom(*a, **k):
        raise RuntimeError("CacheMiss 흉내")
    monkeypatch.setattr(agent, "run", boom)
    with pytest.raises(RuntimeError):
        client.post("/reset", json={"scenario_id": "S6"})
    assert client.get("/trip").json() == before and tools_read._RECORDS == records


@pytest.mark.parametrize("scenario_id", ["S6", "S8"])
def test_reset_without_recording_keeps_previous_trip(client, monkeypatch, tmp_path, scenario_id):
    """#269: 녹화가 없는 장면은 409와 안내로 끝나고, 직전 여행을 지키며, 실제 모델을 부르지 않는다."""
    from functools import partial

    from langchain_anthropic import ChatAnthropic
    from langchain_openai import ChatOpenAI

    from reroute.agent import agent
    from reroute.agent.cache import FileLLMCache

    before, records = client.get("/trip").json(), dict(tools_read._RECORDS)
    empty = tmp_path / "no-cache"
    empty.mkdir()
    # 로컬 녹화(runs/cache)·배포 녹화(sample-data/cache) 모두 빈 폴더로
    monkeypatch.setattr(agent, "FileLLMCache", partial(FileLLMCache, cache_dir=empty, shipped_dir=empty))
    monkeypatch.setattr(agent, "make_model", real_make_model)  # 모듈을 불러올 때 잡아 둔 실제 모델(conftest가 가짜로 바꾸기 전)
    monkeypatch.setenv("REROUTE_MODE", "cached")  # 키 없는 새 클론과 같게: 로컬 .env의 키가 있어도 재생만

    def no_network(*a, **k):
        raise AssertionError("녹화 누락에서 실제 모델 호출 시도")
    for model in (ChatOpenAI, ChatAnthropic):
        monkeypatch.setattr(model, "_generate", no_network)
        monkeypatch.setattr(model, "_agenerate", no_network)

    r = client.post("/reset", json={"scenario_id": scenario_id})
    assert r.status_code == 409
    assert r.json()["detail"] == f"{scenario_id}의 녹화된 응답이 없어 이 장면을 열 수 없어요. 기존 여행은 그대로예요."
    assert client.get("/trip").json() == before and tools_read._RECORDS == records


@pytest.mark.parametrize("origin", ["http://localhost:5173", "https://reroute-demo.vercel.app"])
def test_cors_allows_frontend(client, origin):
    r = client.options("/trip", headers={"Origin": origin, "Access-Control-Request-Method": "GET"})
    assert r.headers["access-control-allow-origin"] == origin


def test_cors_blocks_other_sites(client):
    r = client.options("/trip", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in r.headers


# --- 공개 서버 보호 (#40) ---

@pytest.fixture
def public(monkeypatch):
    """공개 서버 + 키 있는 상태(가만두면 replay = 유료). 하루 사용량은 0에서 시작."""
    from reroute import api

    for k, v in {"REROUTE_PUBLIC": "1", "REROUTE_DEMO_KEY": "demo-pass", "REROUTE_MODE": "replay",
                 "OPENAI_API_KEY": "test-only"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(api, "_USED", {"day": None, "calls": 0})
    return TestClient(app)


def test_public_defaults_to_cached(public):
    assert public.post("/reset").json()["mode"] == "cached"
    assert public.post("/reset", headers={"X-Demo-Key": "wrong-pass"}).json()["mode"] == "cached"


def test_public_paid_only_with_demo_key(public):
    from reroute import api

    trip = public.post("/reset", headers={"X-Demo-Key": "demo-pass"}).json()
    assert trip["mode"] == "replay"
    assert api._USED["calls"] == sum(s["llm_calls"] for s in trip["steps"]) > 0


def test_public_without_demo_key_env_never_paid(public, monkeypatch):
    monkeypatch.delenv("REROUTE_DEMO_KEY")
    assert public.post("/reset", headers={"X-Demo-Key": ""}).json()["mode"] == "cached"


def test_daily_limit_stops_paid_calls(public, monkeypatch):
    from datetime import UTC, datetime

    from reroute import api

    monkeypatch.setattr(api, "_USED", {"day": datetime.now(UTC).date(), "calls": api.DAILY_LLM_CALLS})
    r = public.post("/reset", headers={"X-Demo-Key": "demo-pass"})
    assert r.status_code == 429 and api._USED["calls"] == api.DAILY_LLM_CALLS
    assert public.post("/reset").json()["mode"] == "cached"  # 녹화 재생은 상한과 무관하게 계속 된다


def test_render_is_public_even_without_flag(public, monkeypatch):
    monkeypatch.delenv("REROUTE_PUBLIC")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://example.onrender.com")  # Render가 자동으로 넣는 값
    assert public.post("/reset").json()["mode"] == "cached"


def test_mode_is_checked_per_request(public):
    """암호로 초기화한 뒤에도 암호 없는 요청은 유료 모드를 이어 쓰지 않는다."""
    assert public.post("/reset", headers={"X-Demo-Key": "demo-pass"}).json()["mode"] == "replay"
    assert public.post("/reject", json={"reason": "cost_over"}).json()["trip"]["mode"] == "cached"


def test_daily_limit_checked_per_event(public, monkeypatch):
    from reroute import api

    public.post("/reset", headers={"X-Demo-Key": "demo-pass"})
    monkeypatch.setitem(api._USED, "calls", api.DAILY_LLM_CALLS)
    r = public.post("/approve", headers={"X-Demo-Key": "demo-pass"})
    assert r.status_code == 429 and api._USED["calls"] == api.DAILY_LLM_CALLS
    assert public.post("/approve").status_code == 200  # 암호 없는 요청은 녹화 재생으로 계속
