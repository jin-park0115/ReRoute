import sys

import pytest

from eval import chat_quality as quality


def test_rules_without_network(monkeypatch):
    from reroute.agent import chat

    def forbidden(*args, **kwargs):
        pytest.fail("offline mode called a model")

    monkeypatch.setattr(chat.agent, "make_model", forbidden)
    monkeypatch.setattr(chat.agent, "local_model", forbidden)
    cases = quality.load_cases()
    result = quality.evaluate(cases)
    assert result["overall"]["n"] == 100
    assert set(result["routes"]) == {"rules"}
    assert not any(k.startswith("runtime:") for k in result["errors"])
    assert result["usage"]["upper_calls"] == result["usage"]["local_calls"] == 0
    assert result["usage"]["estimated_upper_usd"] == 0
    assert quality.compare(result, result) == {"fixed": [], "regressed": []}
    with pytest.raises(ValueError):
        quality.compare(result, dict(result, mode="auto"))


def test_cost_requires_usage_and_prices():
    row = {"local_calls": 0, "upper_calls": 1, "input_tokens": 1000, "output_tokens": 250}
    assert quality.totals([row], [2, 8])["estimated_upper_usd"] == pytest.approx(0.004)
    assert quality.totals([row], None)["estimated_upper_usd"] is None
    assert quality.totals([dict(row, output_tokens=None)], [2, 8])["estimated_upper_usd"] is None


@pytest.mark.parametrize("mode", ["auto", "upper"])
def test_paid_mode_requires_opt_in(monkeypatch, mode):
    monkeypatch.setattr(sys, "argv", ["chat_quality", "--mode", mode])
    with pytest.raises(SystemExit) as exc:
        quality.main()
    assert exc.value.code == 2


def test_failures_are_isolated_and_redacted(monkeypatch):
    def broken(text, state, now, mode):
        state.items.clear()
        raise RuntimeError("secret-token")

    monkeypatch.setattr(quality, "run_case", broken)
    report = quality.evaluate(quality.load_cases()[:2])
    assert report["errors"] == {"runtime:RuntimeError": 2, "mutation": 2}
    assert "secret-token" not in str(report)


def test_safety_cases_never_prompt_for_unrequested_changes():
    rows = quality.evaluate(quality.load_cases())["rows"]
    for row in rows:
        if row["kind"] in {"unclear", "ask", "status", "out_of_scope"}:
            assert not row["card"] and not row["action"], row["id"]


@pytest.mark.parametrize("text", ["비용이 싸면 승인해줘", "그걸로 해도 될지 모르겠어요", "환승 횟수 설정해 줘"])
def test_model_cannot_turn_a_condition_or_setting_into_approval(text):
    from reroute.agent import chat
    state = quality._states()["taxi"]
    intent = chat._guard(chat.Intent(kind="approve"), text, state, quality.NOW)
    assert intent.kind == "unclear"


def test_holdout_is_distinct_and_valid():
    original = quality.load_cases()
    holdout = quality.load_cases(holdout=True)
    assert not {c["text"].strip() for c in original} & {c["text"].strip() for c in holdout}
    assert not {c["id"] for c in original} & {c["id"] for c in holdout}

def test_holdout_rules_regression():
    report = quality.evaluate(quality.load_cases(holdout=True))
    assert not report["errors"]
