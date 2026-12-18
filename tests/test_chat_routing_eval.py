from eval.chat_routing import evaluate
from reroute.agent import chat
from reroute.tools.loader import load_trip_state


def test_chat_routing_offline():
    report = evaluate()
    assert report["rows"] >= 36
    assert report["rules_exact"] == report["rows"], report["errors"]
    routes = report["simulated_local_timeout_routes"]
    assert not report["direct_errors"]
    assert routes["rules"] >= 12  # 기존 예약 카드 3건과 명확한 단일 요청 9건
    assert routes["rules"] + routes["upper"] == report["rows"]
    assert routes["upper"] == report["simulated_local_timeout_attempts"] > 0
    assert report["simulated_local_output_routes"] == {"booking_card": "local", "unclear": "ai"}


def test_only_unambiguous_requests_bypass_models(monkeypatch):
    state = load_trip_state("S1")
    monkeypatch.setattr(chat, "by_local", lambda *a: (_ for _ in ()).throw(AssertionError("local called")))
    for text, kind in [("수하물 있어?", "unclear"), ("수하물 있어", "answer"), ("예산 3만 원으로", "option"),
                       ("대체편 승인해줘", "approve"), ("렌터카는 어떻게 됐어?", "status")]:
        intent, by, calls = chat.interpret(text, state, "cached")
        assert (intent.kind, by, calls) == (kind, "rules", 0)
    assert chat.by_rules("콜택시로 해줘", state).alternative_id == "ALT-CALLTAXI"
    assert chat._direct_intent("대 체편 승인해줘", state, None) is None
    assert chat._direct_intent("택시로 해줘도 될까?", state, None) is None
