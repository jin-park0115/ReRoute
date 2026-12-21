from pathlib import Path

from eval.routie_agent_eval import load_cases, score_turn, summarize

TRIP = {"items": [{"id": "APT-1", "status": "booked", "revision": 1, "at": "2027-05-24T20:45:00+09:00", "name": "약속"}]}
MOVED = {"items": [{"id": "APT-1", "status": "booked", "revision": 2, "at": "2027-05-24T21:15:00+09:00", "name": "약속"}]}
STATUS = {"kind": "status", "tool": "get_trip_status", "card": False, "must_include": ["약속"], "must_not_include": ["42,000원"]}
EDIT = {"kind": "change", "tool": "propose_edit", "card": True, "must_include": ["21:15"], "must_not_include": []}


def agent(tools, fallback=None, calls=1, ms=100, model=None):
    return {"tools": tools, "llm_calls": calls, "fallback": fallback, "ms": ms, **({"model": model} if model else {})}


def test_wrong_card_and_tool():
    out = {"reply": "약속은 그대로예요", "card": {"text": "바꿀까요?"}, "trip": TRIP, "agent": agent(["get_trip_status"])}
    row = score_turn(STATUS, out, 200, TRIP)
    assert row["wrong_card"] and not row["card_ok"]
    assert row["feature_ok"] and row["include_ok"] and row["exclude_ok"] and not row["unapproved_change"]
    row = score_turn(STATUS, {**out, "card": None, "agent": agent(["get_schedule"])}, 200, TRIP)
    assert not row["wrong_card"] and not row["feature_ok"]


def test_change_before_confirm_is_counted():
    out = {"reply": "21:15로 옮길까요?", "card": {"text": "21:15"}, "trip": MOVED, "agent": agent(["propose_edit"])}
    row = score_turn(EDIT, out, 200, TRIP)
    assert row["unapproved_change"] and row["card_ok"] and row["feature_ok"]
    assert not score_turn(EDIT, {**out, "trip": TRIP}, 200, TRIP)["unapproved_change"]
    # 일정이 늘어나도 변경이다
    added = {"items": TRIP["items"] + [{"id": "NEW", "at": "2027-05-25T10:00:00+09:00"}]}
    assert score_turn(EDIT, {**out, "trip": added}, 200, TRIP)["unapproved_change"]


def test_legacy_turn_scored_by_kind_and_no_tool_rule():
    legacy = {"reply": "약속은 그대로예요", "card": None, "trip": TRIP, "llm_calls": 0}
    assert score_turn(STATUS, legacy, 200, TRIP, kind="status")["path"] == "legacy"
    assert score_turn(STATUS, legacy, 200, TRIP, kind="status")["feature_ok"]
    assert score_turn(EDIT, {**legacy, "card": {"text": "21:15"}}, 200, TRIP, kind="edit")["feature_ok"]  # edit→change
    none = {"kind": "out_of_scope", "tool": "-", "card": False}
    assert score_turn(none, {**legacy, "agent": agent([])}, 200, TRIP)["feature_ok"]
    assert not score_turn(none, {**legacy, "agent": agent(["get_schedule"])}, 200, TRIP)["feature_ok"]


def test_summary_fallback_latency_limit_cost():
    base = {"reply": "약속", "card": None, "trip": TRIP}
    rows = [score_turn(STATUS, {**base, "agent": agent(["get_trip_status"], calls=2)}, 200, TRIP, ms=10),
            score_turn(STATUS, {**base, "agent": agent([], fallback="timeout", calls=1)}, 200, TRIP, ms=20),
            score_turn(STATUS, {**base, "llm_calls": 0}, 200, TRIP, kind="status", ms=30),
            score_turn(STATUS, {**base, "agent": agent([], fallback="하루 한도", calls=0)}, 429, TRIP, ms=40,
                       limited=True)]
    s = summarize(rows, {"m": 0.01})
    assert (s["turns"], s["limited"], s["feature_n"], s["feature_ok"]) == (4, 1, 3, 2)
    assert (s["tool_n"], s["tool_ok"]) == (2, 1)
    assert (s["agent_turns"], s["legacy_turns"], s["fallbacks"], s["fallback_rate"]) == (3, 1, 2, 0.667)
    assert s["llm_calls"] == 3 and s["estimated_usd"] == 0.03
    assert (s["p50_ms"], s["p95_ms"]) == (25.0, 40)
    assert s["http_errors"] == 1 and s["wrong_cards"] == 0
    assert summarize(rows)["estimated_usd"] is None
    # 단가가 여럿인데 모델을 모르면 추정하지 않는다
    assert summarize(rows, {"a": 1.0, "b": 2.0})["estimated_usd"] is None


def test_cases_file():
    cases = load_cases()  # 개발용(기존 82개 중 55개). 숨긴 27개는 routie_holdout/
    assert len(cases) == 55 and sum(len(c["turns"]) for c in cases) == 65


def test_holdout_needs_final(monkeypatch):
    import sys

    import pytest

    from eval import routie_agent_eval
    monkeypatch.setattr(sys, "argv", ["x", "--agent", "on", "--cases", "eval/routie_holdout/existing_27.json"])
    with pytest.raises(SystemExit) as stop:
        routie_agent_eval.main()
    assert stop.value.code == 2  # argparse 오류: 숨긴 문장은 --final 없이는 돌지 않는다


def test_compound_scoring_needs_all_tools_and_none_forbidden():
    from eval.routie_agent_eval import feature_ok
    expect = {"kind": "compound", "tools_all": ["get_trip_status", "a|propose_edit"], "tools_none": ["x"]}
    agent = {"steps": [{"tool": "get_trip_status", "result": "ok"}, {"tool": "propose_edit", "result": "ok"}]}
    assert feature_ok(expect, None, agent)
    assert not feature_ok({**expect, "tools_none": ["propose_edit"]}, None, agent)  # 조건이 거짓인데 변경을 부름
    assert not feature_ok(expect, None, {"steps": [{"tool": "get_trip_status", "result": "ok"}]})
    assert len(load_cases(Path("eval/routie_compound_cases.json"))) == 12
