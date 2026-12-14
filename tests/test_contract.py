"""#3 완료 기준: 임시 버전만으로 replay("S1")이 끝까지 돌고 형식대로 기록 한 줄이 남는다."""

import json
from typing import get_args

from reroute.pipeline.runner import replay
from reroute.tools.loader import load_trip_state
from reroute.types import DecisionKind, RunLogLine

LOG_KEYS = {"scenario_id", "event_id", "mode", "decision", "reason", "at_risk",
            "proposal_status", "tool_calls", "llm_calls", "citations", "ts"}


def test_sample_state_fits_types():
    state = load_trip_state()
    assert [i.id for i in state.items] == ["FLT-1", "CAR-1", "APT-1", "HTL-1", "TKT-1"]


def test_replay_s1_writes_one_log_line(tmp_path):
    result = replay("S1", runs_dir=tmp_path)

    (line,) = result["log"]
    assert set(line) == LOG_KEYS == set(RunLogLine.model_fields)
    assert line["decision"] in get_args(DecisionKind)
    assert line["decision"] == "intervene" and line["proposal_status"] == "pending_approval"

    (out,) = tmp_path.glob("S1-*.jsonl")
    assert json.loads(out.read_text(encoding="utf-8").splitlines()[0]) == line
