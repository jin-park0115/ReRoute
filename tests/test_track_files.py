"""#105 트랙별 시나리오 파일: 시나리오 파일은 load_all_scenarios 하나로만 읽는다."""

import json

import pytest

from eval import check_scenarios
from reroute.pipeline import runner
from reroute.tools import loader


def _base(kind):
    return json.loads(loader.BASE[kind].read_text(encoding="utf-8"))["scenarios"]


def _track(tmp_path, monkeypatch, *files, kind="dev"):
    """실제 트랙 폴더 대신 tmp 폴더를 쓴다(트랙에 데이터가 생겨도 테스트가 흔들리지 않게)."""
    folder = tmp_path / kind
    folder.mkdir(exist_ok=True)
    monkeypatch.setitem(loader.TRACKS, kind, folder)
    for name, rows in files:
        (folder / name).write_text(json.dumps({"scenarios": rows}, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("kind", ["dev", "eval"])
def test_empty_track_files_change_nothing(kind, tmp_path, monkeypatch):
    _track(tmp_path, monkeypatch, ("flight.json", []), ("chat.json", []), kind=kind)
    assert loader.load_all_scenarios(kind) == _base(kind)


def test_duplicate_id_is_error(tmp_path, monkeypatch):
    _track(tmp_path, monkeypatch, ("flight.json", [_base("dev")[0]]))
    with pytest.raises(ValueError, match="중복: S1"):
        loader.load_all_scenarios("dev")


def test_track_scenario_loads_like_base(tmp_path, monkeypatch):
    s8 = {**_base("dev")[0], "scenario_id": "S8"}
    _track(tmp_path, monkeypatch, ("chat.json", []), ("flight.json", [s8]))
    assert [s["scenario_id"] for s in loader.load_all_scenarios("dev")][-1] == "S8"
    _, events = loader.load_scenario_inputs("S8")
    assert events == loader.load_scenario_inputs("S1")[1]


def test_dev_scenarios_in_number_order(tmp_path, monkeypatch):
    rows = [{**_base("dev")[0], "scenario_id": sid} for sid in ("S10", "S9")]
    _track(tmp_path, monkeypatch, ("a.json", rows[:1]), ("b.json", rows[1:]))
    assert runner.dev_scenarios()[-3:] == ["S7", "S9", "S10"]


def _e21(tmp_path, monkeypatch, overrides):
    e21 = {**_base("eval")[0], "scenario_id": "E21", "state_overrides": overrides}
    _track(tmp_path, monkeypatch, ("flight.json", [e21]), kind="eval")
    return loader.load_scenario_inputs("E21")[0].traveler


def test_new_traveler_options_can_be_set(tmp_path, monkeypatch):
    traveler = _e21(tmp_path, monkeypatch, {"traveler.allow_flight_change": False, "traveler.notify_by": "sms"})
    assert traveler["allow_flight_change"] is False and traveler["notify_by"] == "sms"  # 명시한 false 보존
    assert "preferred_transport" not in traveler  # 안 적은 옵션은 넣지 않음(녹화 입력 그대로)


def test_unspecified_options_keep_state_unchanged(tmp_path, monkeypatch):
    assert _e21(tmp_path, monkeypatch, {}) == loader.load_trip_state().traveler


def test_unknown_traveler_key_is_rejected(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="잘못된 상태 경로"):
        _e21(tmp_path, monkeypatch, {"traveler.no_such_option": 1})


def test_check_rejects_wrong_prefix_in_track(tmp_path, monkeypatch):
    _track(tmp_path, monkeypatch, ("flight.json", [{**_base("eval")[0], "scenario_id": "E40"}]))
    errors, _, _ = check_scenarios.check_scenarios()
    assert any("맞지 않는 scenario_id 'E40'" in e for e in errors)


def test_track_counts_cover_every_track_scenario():
    from reroute.tools.loader import load_all_scenarios, scenario_files
    tracks = check_scenarios.track_counts()
    for kind in ("dev", "eval"):
        fixed = len(json.loads(scenario_files(kind)[0].read_text(encoding="utf-8"))["scenarios"])
        assert fixed + sum(c[kind] for c in tracks.values()) == len(load_all_scenarios(kind))
