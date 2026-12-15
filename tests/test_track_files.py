"""#105 트랙별 시나리오 파일: 시나리오 파일은 load_all_scenarios 하나로만 읽는다."""

import json

import pytest

from reroute.tools import loader


def _base(kind):
    return json.loads(loader.BASE[kind].read_text(encoding="utf-8"))["scenarios"]


@pytest.mark.parametrize("kind", ["dev", "eval"])
def test_empty_track_files_change_nothing(kind):
    assert loader.load_all_scenarios(kind) == _base(kind)


def _track(tmp_path, monkeypatch, *files):
    monkeypatch.setitem(loader.TRACKS, "dev", tmp_path)
    for name, rows in files:
        (tmp_path / name).write_text(json.dumps({"scenarios": rows}, ensure_ascii=False), encoding="utf-8")


def test_duplicate_id_is_error(tmp_path, monkeypatch):
    s1 = _base("dev")[0]
    _track(tmp_path, monkeypatch, ("flight.json", [s1]))
    with pytest.raises(ValueError, match="중복: S1"):
        loader.load_all_scenarios("dev")


def test_track_scenario_loads_like_base(tmp_path, monkeypatch):
    s8 = {**_base("dev")[0], "scenario_id": "S8"}
    _track(tmp_path, monkeypatch, ("chat.json", []), ("flight.json", [s8]))
    assert [s["scenario_id"] for s in loader.load_all_scenarios("dev")][-1] == "S8"
    _, events = loader.load_scenario_inputs("S8")
    assert events == loader.load_scenario_inputs("S1")[1]
