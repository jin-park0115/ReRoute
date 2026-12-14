import json

from eval.check_scenarios import CATEGORIES, FILES, check_scenarios


def test_scenario_sets():
    errors, counts, _ = check_scenarios()
    assert not errors, "\n".join(errors)
    assert counts["dev"].total() == 7
    assert counts["eval"].total() == 17
    combined = counts["dev"] + counts["eval"]
    assert combined.total() == 24
    assert combined == dict.fromkeys(CATEGORIES, 6)


def test_wrong_pickup_at_closing_boundary(tmp_path):
    data = json.loads(FILES["eval"].read_text(encoding="utf-8"))
    scenario = next(row for row in data["scenarios"] if row["scenario_id"] == "E09")
    scenario["expected"]["timing"]["pickup_ok"] = False
    path = tmp_path / "scenarios_eval.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    errors, _, _ = check_scenarios({**FILES, "eval": path})
    assert len(errors) == 1
    assert "E09 timing 불일치" in errors[0]
