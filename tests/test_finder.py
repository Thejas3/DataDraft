"""Bounded trade finder (§8): weak positions, pruning, the both-gain filter, ranking,
variety, the deadline, and the 60 s budget on the recorded 12-team league."""

import time

from conftest import from_recorded, synthetic
from datadraft import finder
from datadraft.cli import render_finds
from datadraft.delta import Evaluator, Trade, horizon
from datadraft.engine import evaluate
from datadraft.projections import project

# Team 1 is deep at RB and thin at WR; team 2 the reverse. RB3 for WR5 is +6 for team 1
# (WR5 replaces WR2, RB6 takes FLEX) and +7 for team 2 (RB3 replaces RB5, WR6 takes FLEX).
A = ["QB1", "RB1", "RB2", "RB3", "RB6", "WR1", "WR2", "TE1"]
B = ["QB2", "RB4", "RB5", "WR3", "WR4", "WR5", "WR6", "TE2"]
PTS = {"QB1": 20, "RB1": 18, "RB2": 16, "RB3": 15, "RB6": 14, "WR1": 9, "WR2": 8, "TE1": 8,
       "QB2": 20, "RB4": 7, "RB5": 6, "WR3": 17, "WR4": 16, "WR5": 15, "WR6": 13, "TE2": 8}


def finds(snap, rid=1):
    return evaluate({"type": "finder", "roster_id": rid}, snap.snapshot_id, snapshot=snap)


def test_weak_positions_are_below_the_league_median():
    by_team = {1: {"RB": [18, 16], "WR": [9, 8]}, 2: {"RB": [7, 6], "WR": [17, 16]},
               3: {"RB": [12, 11], "WR": [12, 11]}}
    # Medians by rank: RB 12 / 11, WR 12 / 11. Team 3 sits exactly on them: not weak.
    assert finder.weak_positions(by_team) == {1: {"WR"}, 2: {"RB"}, 3: set()}


def test_finds_a_swap_that_helps_both_lineups():
    res = finds(synthetic({1: A, 2: B}, PTS))
    f = res.finds
    assert f.needs == ["WR"] and f.picks
    best = f.picks[0]
    assert set(best.trade.give) <= {"RB1", "RB2", "RB3", "RB6"}
    assert set(best.trade.get) <= {"WR3", "WR4", "WR5", "WR6"} and best.fills == ["WR"]
    for p in f.picks:
        assert p.delta.me.delta > 0 and p.delta.them.delta > 0
    assert [p.delta.me.delta for p in f.picks] == sorted((p.delta.me.delta for p in f.picks),
                                                       reverse=True)


def test_each_pick_brings_in_different_players():
    f = finds(synthetic({1: A, 2: B}, PTS)).finds
    got = [x for p in f.picks for x in p.trade.get]
    assert len(got) == len(set(got)) and len(f.picks) <= finder.SHOW


def test_picks_match_a_canonical_ruling():
    snap = synthetic({1: A, 2: B}, PTS)
    p = finds(snap).finds.picks[0]
    t = p.trade
    again = Evaluator(snap, project(snap), horizon(snap, t.give + t.get)).trade(
        Trade(1, 2, t.give, t.get))
    assert (again.me.delta, again.them.delta) == (p.delta.me.delta, p.delta.them.delta)


def test_no_ideas_when_nobody_gains():
    even = {p: 10 for p in PTS}
    f = finds(synthetic({1: A, 2: B}, even)).finds
    assert f.picks == []
    assert "No trade found" in render_finds(finds(synthetic({1: A, 2: B}, even)))


def test_closed_after_the_deadline():
    late = synthetic({1: A, 2: B}, PTS, settings={"trade_deadline": 8})
    res = finds(late)
    assert res.finds is None and "deadline" in res.error
    assert "unavailable" in render_finds(res)


def test_render_lists_ideas_with_both_deltas():
    out = render_finds(finds(synthetic({1: A, 2: B}, PTS)))
    assert "# Trade ideas: Team 1" in out and "Your weak spots: WR" in out
    assert "| You send | You get | From |" in out and "Team 2" in out


def test_recorded_league_within_budget(recorded_raw):
    snap = from_recorded(recorded_raw, league_type=0)
    t = time.time()
    f = finds(snap, 1).finds
    assert time.time() - t < 60  # §8 target for a 12-team league with standard slots
    assert 0 < f.scanned <= finder.POOL and f.considered >= f.scanned
    for p in f.picks:
        assert p.trade.me == 1 and p.delta.me.delta > 0 and p.delta.them.delta > 0
