"""The court eval harness (D12): frozen cases are well formed, the checks catch what
they claim to, and a $0 dry run passes end to end."""

import importlib.util
from pathlib import Path

from datadraft import court

RUN = Path(__file__).parents[1] / "evals" / "court" / "run.py"
spec = importlib.util.spec_from_file_location("court_eval", RUN)
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)


def test_cases_are_frozen_and_well_formed():
    cases = ev.load_cases()
    assert len(cases) == 12 and len({c["id"] for c in cases}) == 12
    for c in cases:
        ids = [i["id"] for i in c["items"]]
        assert ids == [f"E{n}" for n in range(1, len(ids) + 1)]
        assert c["items"][0]["value"] == c["verdict"]
        assert f"Verdict: {c['verdict']}." in c["prompt"]
        assert "Team " not in c["prompt"]  # D8: no leaguemate-written names
    verdicts = {c["verdict"] for c in cases}
    assert {"ACCEPT", "REJECT", "TOSS-UP", "COUNTER"} <= verdicts


def test_invented_number_check():
    items = [{"id": "E1", "label": "x", "value": "+6.0"},
             {"id": "E2", "label": "y", "value": "week 12: -3.1 pts"}]
    assert ev.invented_numbers("He adds +6.0 as your WR2.", ["E1"], items) == []
    assert ev.invented_numbers("Week 12 costs you 3.1.", ["E2"], items) == []
    assert ev.invented_numbers("He adds +6.0 over 9 weeks.", ["E1"], items) == ["9"]
    assert ev.invented_numbers("He adds +6.0.", ["E2"], items) == ["+6.0"]  # wrong citation


def test_sweeping_claims_need_the_weeks_evidence():
    case = {"id": "x", "verdict": "ACCEPT",
            "items": [{"id": "E1", "label": "verdict (fixed)", "value": "ACCEPT"},
                      {"id": "E2", "label": "weeks where your lineup shows a gain",
                       "value": "4 of 4"}]}
    res = court.CourtResult(arguments={"for": [court.Argument("It helps every week.", ["E1"])]})
    assert any("sweeping" in w for w in ev.check(case, res)["warnings"])
    res.arguments["for"][0].evidence_ids = ["E2"]
    assert not any("sweeping" in w for w in ev.check(case, res)["warnings"])


def test_dry_run_passes_and_exercises_regeneration():
    out = ev.run(ev.load_cases(), client=ev.ScriptedClient(), budget_usd=1.0)
    s = out["summary"]
    assert s["pass"] and s["uncited"] == 0 and s["invented"] == 0
    assert 0 < s["mean_regenerations"] <= 1  # every third case needed one retry
