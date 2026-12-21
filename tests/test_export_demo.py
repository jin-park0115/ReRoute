"""시연 기록 내보내기(#270): 임시 폴더에서 만들고 검사를 통과해야 교체. 모델·캐시는 부르지 않는다(가짜 replay)."""
import importlib.util
import json

import pytest

from reroute.agent.cache import CacheMiss
from reroute.pipeline import runner
from reroute.tools.loader import ROOT, load_trip_state

spec = importlib.util.spec_from_file_location("export_demo", ROOT / "scripts" / "export_demo.py")
export = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export)


@pytest.fixture
def out(tmp_path, monkeypatch):
    """배포본: S1·S2와 예약 목록. 새로 돌릴 장면: S1·S2·S3."""
    records = tmp_path / "records"
    records.mkdir()
    for key in ("S1", "S2"):
        (records / f"{key}.jsonl").write_text('{"old": 1}\n', encoding="utf-8")
        (records / f"{key}.state.json").write_text('{"steps": []}', encoding="utf-8")
    (records / "index.json").write_text(json.dumps({"scenarios": [{"id": "S1"}, {"id": "S2"}]}), encoding="utf-8")
    (records / "bookings.json").write_text('{"cards": [{"id": "c1"}]}', encoding="utf-8")
    monkeypatch.setattr(export, "OUT", records)
    monkeypatch.setattr(export, "EXTRA", [])
    monkeypatch.setattr(export, "titles", dict)
    monkeypatch.setattr(export, "load_dotenv", lambda *a: None)  # 테스트 환경에 .env를 읽어 들이지 않는다
    monkeypatch.setattr(runner, "dev_scenarios", lambda: ["S1", "S2", "S3"])
    return records


def fake_replay(missing=(), broken=()):
    def replay(sid, budget, runs_dir, answers=None):
        if sid in missing:
            raise CacheMiss(sid)
        runs_dir.mkdir(exist_ok=True)
        log = runs_dir / f"{sid}-run.jsonl"
        log.write_text("" if sid in broken else '{"new": 1}\n', encoding="utf-8")
        log.with_suffix(".state.json").write_text('{"steps": [1]}', encoding="utf-8")
        return {"path": log, "final_state": load_trip_state()}
    return replay


def snapshot(records):
    return {p.name: p.read_text(encoding="utf-8") for p in records.iterdir()}


def test_all_required_made_replaces_and_keeps_bookings(out, monkeypatch, capsys):
    monkeypatch.setattr(export, "replay_cached", fake_replay())
    (out / "S9.jsonl").write_text("{}", encoding="utf-8")  # 예전에 만든 장면 파일은 지운다
    assert export.main([]) == 0
    files = snapshot(out)
    assert sorted(files) == ["S1.jsonl", "S1.state.json", "S2.jsonl", "S2.state.json", "S3.jsonl", "S3.state.json",
                             "bookings.json", "index.json"]
    assert files["S1.jsonl"] == '{"new": 1}\n' and files["bookings.json"] == '{"cards": [{"id": "c1"}]}'
    assert [s["id"] for s in json.loads(files["index.json"])["scenarios"]] == ["S1", "S2", "S3"]
    assert "추가: ['S3']" in capsys.readouterr().out


@pytest.mark.parametrize(("missing", "broken", "why"), [
    ({"S2"}, (), "S2\tCacheMiss"),  # 배포본 장면의 저장된 응답이 없음: 총건수가 같아도(S2 대신 S3) 실패
    ((), {"S1"}, "S1\tValueError"),  # 빈 기록
])
def test_required_missing_fails_and_keeps_previous(out, monkeypatch, capsys, missing, broken, why):
    monkeypatch.setattr(export, "replay_cached", fake_replay(missing, broken))
    before = snapshot(out)
    assert export.main([]) == 1
    assert snapshot(out) == before  # 기존 배포본 그대로
    err = capsys.readouterr().err
    assert "필수 자료 누락" in err and why in err


def test_optional_skip_is_reported_separately(out, monkeypatch, capsys):
    monkeypatch.setattr(export, "replay_cached", fake_replay(missing={"S3"}))
    assert export.main([]) == 0
    printed = capsys.readouterr().out
    assert "선택 건너뜀" in printed and "S3(CacheMiss)" in printed
    assert not (out / "S3.jsonl").exists()


@pytest.mark.parametrize("missing", [{"S2"}, set()])  # 저장된 응답이 있어도 뺀다(리뷰 P2)
def test_drop_removes_a_shipped_scenario(out, monkeypatch, capsys, missing):
    monkeypatch.setattr(export, "replay_cached", fake_replay(missing=missing))
    assert export.main(["--drop", "S2"]) == 0
    assert not (out / "S2.jsonl").exists() and not (out / "S2.state.json").exists()
    assert "S2" not in [s["id"] for s in json.loads((out / "index.json").read_text(encoding="utf-8"))["scenarios"]]
    assert "뺌: ['S2']" in capsys.readouterr().out


@pytest.mark.parametrize("fail_at", [1, 2])  # 1: 기존 폴더 비키기, 2: 완성본 들이기(리뷰 P2: 예전엔 파일 4개가 이미 바뀜)
def test_swap_failure_restores_previous(out, monkeypatch, capsys, fail_at):
    monkeypatch.setattr(export, "replay_cached", fake_replay())
    real, calls = export.os.replace, []

    def replace(src, dst):
        if str(src) in (str(out), str(out) + ".next"):  # 폴더 교체만 센다(기록 파일 이동은 그대로)
            calls.append(src)
            if len(calls) == fail_at:
                raise PermissionError("잠김")
        return real(src, dst)

    monkeypatch.setattr(export.os, "replace", replace)
    before = snapshot(out)
    assert export.main([]) == 1
    assert snapshot(out) == before  # 기존 기록 그대로, 섞이지 않음
    assert sorted(p.name for p in out.parent.iterdir()) == ["records"]  # .next·.old 남기지 않음
    assert "교체 실패" in capsys.readouterr().err


@pytest.mark.parametrize("bookings", [None, '{"cards": []}', "{"])
def test_static_bookings_are_required(out, monkeypatch, capsys, bookings):
    monkeypatch.setattr(export, "replay_cached", fake_replay())
    if bookings is None:
        (out / "bookings.json").unlink()
    else:
        (out / "bookings.json").write_text(bookings, encoding="utf-8")
    before = snapshot(out)
    assert export.main([]) == 1
    assert snapshot(out) == before and "bookings.json" in capsys.readouterr().err
