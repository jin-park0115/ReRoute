from reroute.tools.alternatives import find_alternatives
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import load_scenario_inputs


def options(sid, **policy):
    state, events = load_scenario_inputs(sid)
    return find_alternatives(state, propagate_delay(state, events[0]), policy)


def test_all_options_and_reasons():
    candidates = options("S1")
    assert candidates[0].id == "ALT-TAXI"
    assert "추천" in candidates[0].reason
    by_id = {a.id: a for a in candidates}
    assert {a.id: (a.arrive.strftime("%H:%M"), a.cost, a.transfers, a.passed)
            for a in candidates} == {
        "ALT-TAXI": ("21:40", 42000, 0, True),
        "ALT-LIMO": ("22:10", 5500, 0, True),
        "ALT-BUS": ("22:30", 3000, 2, False),
        "ALT-CALLTAXI": ("21:35", 58000, 0, False),
    }
    assert "환승 한도 초과" in by_id["ALT-BUS"].reason
    assert "예산 초과" in by_id["ALT-CALLTAXI"].reason
    assert by_id["ALT-TAXI"].model_dump(by_alias=True)["pass"]


def test_budget_only_switches_recommendation():
    cheap = options("S1", max_extra_cost=10000)
    assert cheap == options("E02")
    assert cheap[0].id == "ALT-LIMO"
    assert "예산 초과" in next(a.reason for a in cheap if a.id == "ALT-TAXI")
    assert options("S1", max_extra_cost=42000)[0].id == "ALT-TAXI"


def test_direct_vs_cheapest():
    assert options("S1", priority="cheapest", max_transfers=0)[0].id == "ALT-LIMO"
    assert options("S1", priority="cheapest", max_transfers=None)[0].id == "ALT-BUS"


def test_no_eligible_choice_or_departure():
    late = options("S6")
    assert len(late) == 4
    assert all(not a.passed and "체크인 마감 초과" in a.reason for a in late)
    assert all(not a.passed for a in options("S1", max_extra_cost=0))
    assert not options("S3")
