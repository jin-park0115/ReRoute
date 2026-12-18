"""직전 표시 순서와 서버가 승인하는 이동 대안의 연결을 검사한다."""

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.agent import chat


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    c = TestClient(api.app)
    assert c.post("/reset").is_success
    return c


def ask(c, text):
    result = c.post("/chat", json={"text": text})
    assert result.is_success
    return result.json()


def confirm(c, key, ok=True):
    return c.post("/chat/confirm", json={"card_id": key, "ok": ok})


def test_ordinal_uses_shown_order_and_only_records_preference_after_confirm(client, monkeypatch):
    monkeypatch.setattr(chat, "interpret", lambda *a: pytest.fail("규칙으로 처리해야 함"))
    first = ask(client, "이동 대안 보여줘")
    card = first["card"]
    assert [o["cost"] for o in card["travel_options"]] == [42000, 5500]
    assert card["travel_options"][0]["recommended"]
    assert "_choice_ids" not in str(first) and "_travel_version" not in str(first)
    picked = ask(client, "그럼 두 번째 걸로 해줘")
    assert picked["llm_calls"] == 0 and not picked["trip"]["preferences_log"]
    assert picked["card"]["action"]["chosen_instead"] == "ALT-LIMO"
    assert picked["card"]["travel"]["cost"] == card["travel_options"][1]["cost"]
    assert confirm(client, card["reject_card_id"]).status_code == 404
    trip = confirm(client, picked["card"]["card_id"]).json()["trip"]
    assert trip["preferences_log"][0]["chosen"] == "ALT-LIMO"
    assert trip["items"] == first["trip"]["items"]


@pytest.mark.parametrize("action", ["approve", "reject", "cancel"])
def test_buttons_are_mutually_exclusive(client, action):
    start = ask(client, "이동 대안 보여줘")
    card = start["card"]
    primary, reject = card["card_id"], card["reject_card_id"]
    done = confirm(client, reject if action == "reject" else primary, action != "cancel")
    assert done.is_success
    trip = done.json()["trip"]
    assert trip["proposals"][0]["status"] == {
        "approve": "approved", "reject": "rejected", "cancel": "pending_approval",
    }[action]
    assert bool(trip["preferences_log"]) == (action == "reject")
    assert confirm(client, primary).status_code == confirm(client, reject).status_code == 404
    assert not ask(client, "첫 번째")["card"]


def test_cheaper_uses_named_card_but_no_hidden_ordinals(client):
    ask(client, "택시로 해줘")
    assert not ask(client, "2번")["card"]
    ask(client, "택시로 해줘")
    out = ask(client, "더 싼 건 없어?")
    assert out["llm_calls"] == 0 and out["card"]["action"]["chosen_instead"] == "ALT-LIMO"


def test_unrelated_turn_drops_context_and_changed_schedule_blocks_buttons(client):
    old = ask(client, "이동 대안 보여줘")["card"]
    ask(client, "렌터카 어떻게 됐어?")
    assert not ask(client, "그럼 2번으로")["card"]
    edited = ask(client, "약속 1시간 당겨줘")["card"]
    assert confirm(client, edited["card_id"]).is_success
    for key in ("card_id", "reject_card_id"):
        assert confirm(client, old[key]).status_code == 404


def test_cheaper_filters_and_reindexes_without_applying(client):
    assert not ask(client, "더 싼 건 없어?")["card"]
    ask(client, "이동 대안 보여줘")
    cheap = ask(client, "그것보다 저렴한 거")
    assert [o["cost"] for o in cheap["card"]["travel_options"]] == [5500]
    assert ask(client, "첫 번째")["card"]["action"]["chosen_instead"] == "ALT-LIMO"
    none = ask(client, "더 싼 건 없어?")
    assert not none["card"] and not none["trip"]["preferences_log"]


@pytest.mark.parametrize("text", ["3번", "두 번째 말고", "2번이 더 싸면 해줘"])
def test_ambiguous_choice_never_executes(client, text):
    ask(client, "이동 대안 보여줘")
    out = ask(client, text)
    assert not out["card"] and out["llm_calls"] == 0
    assert out["trip"]["proposals"][0]["status"] == "pending_approval"


def test_budget_change_invalidates_displayed_choices(client):
    old = ask(client, "이동 대안 보여줘")["card"]
    assert client.post("/options", json={"name": "max_extra_cost", "value": 10000}).is_success
    assert not ask(client, "두 번째")["card"]
    assert confirm(client, old["card_id"]).status_code == 404
    assert confirm(client, old["reject_card_id"]).status_code == 404


def test_reset_and_schedule_options_never_reuse_prior_travel_order(client):
    ask(client, "이동 대안 보여줘")
    assert client.post("/reset").is_success
    assert not ask(client, "그럼 2번으로")["card"]
    ask(client, "렌터카 픽업 20시 30분으로 바꿔줘")
    ask(client, "이동 대안 보여줘")
    assert ask(client, "첫 번째 걸로")["card"]["action"]["type"] == "user_approved"


@pytest.mark.parametrize("text", ["2번으로 해 주세요", "더 싼 걸로 해줘"])
def test_polite_pick_never_falls_back_to_default_approval(client, monkeypatch, text):
    ask(client, "이동 대안 보여줘")
    monkeypatch.setattr(chat, "interpret", lambda *a: pytest.fail("기본 승인으로 보내지 않음"))
    assert ask(client, text)["card"]["action"]["chosen_instead"] == "ALT-LIMO"


def test_retry_travel_number_only_until_context_changes(client):
    ask(client, "이동 대안 보여줘")
    assert not ask(client, "3번")["card"]
    assert ask(client, "2번")["card"]["action"]["chosen_instead"] == "ALT-LIMO"
    assert not ask(client, "3번")["card"]
    ask(client, "렌터카 어떻게 됐어?")
    assert not ask(client, "2번")["card"]
    ask(client, "이동 대안 보여줘")
    assert not ask(client, "3번")["card"]
    assert client.post("/options", json={"name": "max_extra_cost", "value": 10000}).is_success
    assert not ask(client, "1번")["card"]


def test_retry_schedule_number_after_invalid_and_failed_options(client):
    ask(client, "약속 22시 30분으로 바꿔줘")
    assert not ask(client, "3번")["card"]
    assert "이동 시간 확인 필요" in ask(client, "2번")["reply"]
    assert ask(client, "1번")["card"]["action"]["type"] == "vendor_request"


def test_replaced_explicit_rejection_cannot_be_confirmed(client):
    old = ask(client, "거절해줘")["card"]
    current = ask(client, "이동 대안 보여줘")["card"]
    assert confirm(client, current["card_id"], False).is_success
    assert confirm(client, old["card_id"]).status_code == 404
    fresh = ask(client, "거절해줘")["card"]
    assert confirm(client, fresh["card_id"]).json()["trip"]["proposals"][0]["status"] == "rejected"
