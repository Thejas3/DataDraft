"""Ledger grading (§9) and band calibration (§11): frozen rulings scored on actuals."""

import math
import statistics

from conftest import synthetic
from datadraft import grade, ledger
from datadraft.cli import render_grades
from datadraft.engine import evaluate, grade_ledger

A = ["QB1", "RB1", "RB2", "WR1", "WR2", "TE1", "WR3"]
B = ["QB2", "RB3", "RB4", "WR4", "WR5", "TE2", "RB5"]
PTS = {"QB1": 20, "RB1": 15, "RB2": 10, "WR1": 14, "WR2": 12, "TE1": 8, "WR3": 9,
       "QB2": 19, "RB3": 16, "RB4": 6, "WR4": 13, "WR5": 11, "TE2": 9, "RB5": 7}
WEEKS = (9, 10, 11, 12)
DONE = {"season": "2026", "week": 13, "season_type": "regular"}


def freeze(text, points=PTS):
    snap = synthetic({1: A, 2: B}, points, weeks=WEEKS)
    res = evaluate({"type": "trade", "text": text}, snap.snapshot_id, snapshot=snap,
                   use_court=False)
    return snap, res


def actuals(overrides=None):
    """points_for that replays the projections as actual results, with overrides."""
    pts = {**PTS, **(overrides or {})}
    return lambda season, week, scoring: {p: float(v) for p, v in pts.items()}


def test_freeze_stores_four_rosters_and_context():
    snap, res = freeze("RB2 Player for RB3 Player")
    (row,) = ledger.rows()
    me, them = row["trade"]["me"], row["trade"]["them"]
    assert "RB2" in me["rosters"]["without"] and "RB3" in me["rosters"]["with"]
    assert "RB3" not in me["rosters"]["without"] and "RB2" in them["rosters"]["with"]
    assert row["context"]["slots"] == ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX"]
    assert row["context"]["positions"]["RB3"] == ["RB"]


def test_accept_is_right_when_the_projection_holds():
    freeze("RB2 Player for RB3 Player")
    rep = grade_ledger(None, state=DONE, points_for=actuals())
    (g,) = rep.grades
    assert (g.verdict, g.status, g.correct) == ("ACCEPT", "graded", True)
    assert g.weeks == list(WEEKS) and g.realized == g.projected == 6.0
    assert g.errors == [0.0] * 4 and rep.accuracy == 1.0


def test_accept_is_wrong_when_the_player_busts():
    freeze("RB2 Player for RB3 Player")
    rep = grade_ledger(None, state=DONE, points_for=actuals({"RB3": 0}))
    (g,) = rep.grades
    assert g.correct is False and g.realized == -10.0 and g.errors == [-16.0] * 4
    assert rep.correct == 0 and rep.graded == 1


def test_hindsight_lineups_ignore_who_was_actually_started():
    # RB4 outscoring everyone only matters if a frozen roster holds him; the trade's
    # value comes from the best lineup each roster could have set.
    freeze("RB2 Player for RB3 Player")
    (g,) = grade_ledger(None, state=DONE, points_for=actuals({"RB4": 40})).grades
    assert g.realized == 6.0 and g.them_realized == g.them_projected


def test_reject_and_pending():
    freeze("RB1 Player for RB4 Player")
    mid = {"season": "2026", "week": 11, "season_type": "regular"}
    (g,) = grade_ledger(None, state=mid, points_for=actuals()).grades
    assert g.verdict == "REJECT" and g.status == "pending" and g.weeks == [9, 10]
    assert g.correct is None and "2 of 4" in g.note
    (g,) = grade_ledger(None, state=DONE, points_for=actuals()).grades
    assert g.status == "graded" and g.correct is True and g.realized < 0


def test_season_over_counts_every_horizon_week():
    assert grade.completed_weeks({"season": "2027", "week": 1}, "2026") >= set(WEEKS)
    assert grade.completed_weeks({"season": "2026", "week": 11}, "2026") == set(range(1, 11))


def test_toss_up_reported_but_not_in_accuracy():
    row = _row("TOSS-UP")
    g = grade.grade_row(row, actuals(), DONE)
    assert g.status == "graded" and g.correct is None and "not graded" in g.note
    rep = grade.grade_all([row], actuals(), DONE)
    assert rep.graded == 0 and rep.accuracy is None


def test_counter_is_graded_on_the_counteroffer():
    row = _row("ACCEPT")
    row["verdict"], row["counter"] = "COUNTER", row["trade"]
    row["trade"] = {**row["trade"], "me": {**row["trade"]["me"], "rosters": None}}
    g = grade.grade_row(row, actuals(), DONE)
    assert g.correct is True and "counteroffer" in g.note


def test_old_rows_backfill_from_their_snapshot():
    snap, _ = freeze("RB2 Player for RB3 Player")
    (row,) = ledger.rows()
    old = {k: v for k, v in row.items() if k != "context"}
    for side in ("me", "them"):
        old["trade"] = {**old["trade"], side: {k: v for k, v in old["trade"][side].items()
                                               if k != "rosters"}}
    assert grade.grade_row(old, actuals(), DONE).status == "ungradable"
    filled = ledger.backfill(old, snap)
    assert filled["trade"]["me"]["rosters"] == row["trade"]["me"]["rosters"]
    assert grade.grade_row(filled, actuals(), DONE).correct is True


def test_invalid_is_not_graded():
    g = grade.grade_row({"key": "k", "verdict": "INVALID", "frozen_at": 0, "trade": None},
                        actuals(), DONE)
    assert g.status == "not graded"


def test_calibration_needs_five_rulings_then_uses_standard_error():
    gs = [grade.Grade(str(i), "ACCEPT", 0, [], [], "graded", weeks=[9, 10, 11, 12],
                      errors=[e, -e, e, -e]) for i, e in enumerate([1, 2, 3, 4])]
    assert grade.calibrate(gs)[0] is None
    gs.append(grade.Grade("5", "REJECT", 0, [], [], "graded", weeks=[9, 10, 11, 12],
                          errors=[5, -5, 5, -5]))
    band, sd, n, note = grade.calibrate(gs)
    errs = [e for g in gs for e in g.errors]
    assert n == 4 and sd == round(statistics.stdev(errs), 2)
    assert band == round(statistics.stdev(errs) / math.sqrt(4), 1)


def test_render_shows_accuracy_and_calibration():
    freeze("RB2 Player for RB3 Player")
    out = render_grades(grade_ledger(None, state=DONE, points_for=actuals()))
    assert "1 of 1 right (100%)" in out and "| ACCEPT | RB2 Player for RB3 Player | 4 |" in out
    assert "calibration needs 5" in out
    assert "No rulings frozen yet" in render_grades(grade.grade_all([], actuals(), DONE))


def _row(verdict):
    freeze("RB2 Player for RB3 Player")
    (row,) = ledger.rows()
    return {**row, "verdict": verdict}


def test_calibration_runs_per_sport():
    def row(i, sport, err):
        week = {"per_week": {"1": 0.0}, "rosters": {"with": ["A"], "without": []}}
        return {"key": f"k{i}", "verdict": "ACCEPT", "frozen_at": 0, "band": 1.0,
                "trade": {"give": [], "get": ["A"], "weeks": [1, 2, 3, 4],
                          "me": {**week, "per_week": {str(w): 0.0 for w in (1, 2, 3, 4)}},
                          "them": {**week, "per_week": {str(w): 0.0 for w in (1, 2, 3, 4)}}},
                "context": {"season": "2026", "sport": sport, "scoring": {},
                            "slots": ["UTIL"] if sport == "nba" else ["FLEX"],
                            "positions": {"A": ["C"] if sport == "nba" else ["RB"]},
                            "names": {}}}

    nfl = [row(i, "nfl", 0) for i in range(5)]
    nba = [row(i + 5, "nba", 0) for i in range(5)]
    state = {"season": "2026", "week": 5}
    # NFL weeks swing by a few points; NBA weeks by tens (three or four games each).
    nfl_pts = iter([2, 4, 1, 5, 3, 6, 2, 4, 3, 1, 5, 2, 4, 6, 1, 3, 2, 5, 4, 3])
    nba_pts = iter([30, 60, 10, 80, 40, 70, 20, 50, 90, 15, 35, 65, 25, 75, 45, 55, 5,
                    85, 40, 60])
    rep = grade.grade_all(nfl + nba, lambda s, w, sc: {"A": float(next(nfl_pts))}, state,
                          (lambda s, w, sc: {"A": {"2026-12-01": float(next(nba_pts))}},
                           state))
    assert rep.suggested_band is None and "calibrated separately" in rep.calibration_note
    nfl_band, nba_band = rep.by_sport["nfl"][0], rep.by_sport["nba"][0]
    assert nfl_band is not None and nba_band > 5 * nfl_band
    assert "- NBA: the data suggests" in render_grades(rep)
    # One sport alone keeps the single top-level suggestion.
    only = grade.grade_all(nfl, lambda s, w, sc: {"A": 3.0}, state)
    assert set(only.by_sport) == {"nfl"} and only.calibration_note == only.by_sport["nfl"][3]
