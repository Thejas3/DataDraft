"""Monte Carlo playoff odds: real matchups, standings, shared draws for trades, and
depth as insurance (§7)."""

import copy

import numpy as np

from conftest import replace, synthetic
from datadraft import odds
from datadraft.cli import render_odds, render_trade_odds
from datadraft.engine import evaluate
from datadraft.lineup import starting_slots
from datadraft.projections import project

WEEKS = (9, 10, 11, 12)  # 9-11 regular season, 12 the final
SETTINGS = {"playoff_week_start": 12, "playoff_teams": 2}
STRONG = ["QB1", "RB1", "RB2", "WR1", "WR2", "TE1", "WR3"]
T2 = ["QB2", "RB3", "RB4", "WR4", "WR5", "TE2", "RB5"]
T3 = ["QB3", "RB6", "RB7", "WR6", "WR7", "TE3", "WR8"]
WEAK = ["QB4", "RB8", "RB9", "WR9", "WR10", "TE4", "RB10"]
PTS = {**{p: 20 for p in STRONG}, **{p: 12 for p in T2}, **{p: 12 for p in T3},
       **{p: 5 for p in WEAK}}
SCHEDULE = {w: [{"roster_id": a, "matchup_id": m} for m, pair in enumerate(pairs, 1)
                for a in pair]
            for w, pairs in {9: [(1, 2), (3, 4)], 10: [(1, 3), (2, 4)],
                             11: [(1, 4), (2, 3)]}.items()}


def league(wins=None):
    snap = synthetic({1: STRONG, 2: T2, 3: T3, 4: WEAK}, PTS, weeks=WEEKS, settings=SETTINGS)
    if wins:
        rosters = copy.deepcopy(snap.rosters)
        for r in rosters:
            r["settings"] = {"wins": wins.get(r["roster_id"], 0), "losses": 0, "fpts": 0}
        snap = replace(snap, rosters=rosters)
    return snap


def run(snap, **kw):
    return evaluate({"type": "odds", "schedule": SCHEDULE, **kw}, snap.snapshot_id,
                    snapshot=snap)


def test_schedule_pairs_by_matchup_id():
    sched = odds.schedule_from_matchups(SCHEDULE | {12: [{"roster_id": 1, "matchup_id": None}]})
    assert sched[9] == [(1, 2), (3, 4)] and sched[12] == []


def test_odds_add_up_to_playoff_spots_and_favor_the_strong_team():
    o = run(league()).odds
    assert o.weeks == (9, 10, 11) and o.playoff_teams == 2
    assert abs(sum(t.playoff for t in o.teams.values()) - 2) < 1e-9
    assert o.teams[1].playoff > 0.95 and o.teams[4].playoff < 0.05
    assert all(abs(sum(t.seeds) - 1) < 1e-3 for t in o.teams.values())


def test_same_snapshot_same_odds():
    a, b = run(league()).odds, run(league()).odds
    assert {r: t.playoff for r, t in a.teams.items()} == {r: t.playoff for r, t in b.teams.items()}


def test_current_wins_count():
    o = run(league(wins={4: 8})).odds  # the weak team already has 8 wins in hand
    assert o.teams[4].wins == 8 and o.teams[4].playoff == 1.0


def test_bench_depth_covers_absences():
    snap = league()
    m = project(snap)
    draws = odds.Draws(snap, m, "seed", 4000)
    slots = starting_slots(snap.roster_positions)
    thin = odds.team_scores(snap, m, draws, STRONG, 9, slots)
    deep = odds.team_scores(snap, m, draws, STRONG + ["RB3"], 9, slots)
    assert (deep >= thin - 1e-9).all() and deep.mean() > thin.mean()
    # Only absences make the bench matter: without them the two are identical.
    saved = dict(odds.ABSENCE)
    try:
        odds.ABSENCE.update({k: 0.0 for k in odds.ABSENCE})
        d0 = odds.Draws(snap, m, "seed", 500)
        assert np.allclose(odds.team_scores(snap, m, d0, STRONG, 9, slots),
                           odds.team_scores(snap, m, d0, STRONG + ["RB3"], 9, slots))
    finally:
        odds.ABSENCE.update(saved)


def test_trade_odds_share_draws_with_the_plain_run():
    snap = league()
    res = evaluate({"type": "trade-odds", "text": "WR3 Player for RB3 Player",
                    "schedule": SCHEDULE}, snap.snapshot_id, snapshot=snap)
    to = res.trade_odds
    plain = run(snap).odds
    assert {r: t.playoff for r, t in to.before.teams.items()} == \
        {r: t.playoff for r, t in plain.teams.items()}
    assert res.ruling.verdict in ("ACCEPT", "REJECT", "TOSS-UP", "COUNTER")
    assert not res.ledger_key  # odds previews are never frozen
    assert abs(sum(t.playoff for t in to.after.teams.values()) - 2) < 1e-9


def test_a_trade_that_guts_a_team_lowers_its_odds():
    snap = league()
    res = evaluate({"type": "trade-odds", "text": "QB2 Player, RB3 Player for RB10 Player",
                    "schedule": SCHEDULE}, snap.snapshot_id, snapshot=snap)
    to = res.trade_odds
    assert to.me == 2 and to.change(2) < 0 and to.change(4) > 0


def test_regular_season_over():
    late = replace(league(), current_week=12)
    assert "regular season is over" in run(late).error


def test_renders():
    out = render_odds(run(league()))
    assert "# Playoff odds" in out and "| Team 1 | 0 |" in out and "top 2 make" in out
    snap = league()
    res = evaluate({"type": "trade-odds", "text": "WR3 Player for RB3 Player",
                    "schedule": SCHEDULE}, snap.snapshot_id, snapshot=snap)
    t = render_trade_odds(res)
    assert "| Team 1 |" in t and "| Team 2 |" in t and "Same 2,000 simulated seasons" in t


def test_vectorized_lineups_match_the_exact_solver():
    snap = league()
    m = project(snap)
    slots = starting_slots(snap.roster_positions)
    roster = STRONG + ["RB3", "WR4", "TE2"]
    saved = dict(odds.ABSENCE)
    try:
        odds.ABSENCE.update({k: 0.3 for k in odds.ABSENCE})  # many absences
        draws = odds.Draws(snap, m, "seed", 300)
        fast = odds.team_scores(snap, m, draws, roster, 9, slots)
    finally:
        odds.ABSENCE.update(saved)
    from datadraft.lineup import Candidate, optimal
    from datadraft.projections import cell, positions
    for i in range(300):
        cands = [Candidate(p, positions(snap.players, p),
                           0.0 if draws.get(9, p)[1][i] else cell(m, 9, p).points)
                 for p in sorted(roster)]
        _, lineup = optimal(cands, slots)
        exact = sum(draws.get(9, p)[0][i] for p in lineup if not draws.get(9, p)[1][i])
        assert abs(fast[i] - exact) < 1e-9


def test_designated_players_sit_at_measured_odds_instead_of_twice():
    """A Questionable WR's projection already carries his discount: the simulation makes
    him sit at the measured rate (no extra random absence) and keeps his expected points."""
    from datadraft.projections import PLAY_SHARE

    snap = synthetic({1: ["WR1", "WR2"]}, {"WR1": 10, "WR2": 10}, weeks=(9, 10),
                     status={"WR1": "Questionable"})
    m = project(snap)
    q = m[9]["WR1"]
    assert q.availability.startswith("Questionable") and q.points < 10
    d = odds.Draws(snap, m, "seed", 20000)
    pts, out = d.get(9, "WR1")
    share = PLAY_SHARE["Questionable"]["WR"]
    assert abs(out.mean() - (1 - share)) < 0.01
    assert abs((pts * ~out).mean() - q.points) / q.points < 0.03  # same expected points
    # next week he's undesignated: the ordinary horizon-based absence again
    _, out10 = d.get(10, "WR1")
    assert out10.mean() < 0.2
    # an undesignated teammate this week keeps the ordinary absence rate
    _, out2 = d.get(9, "WR2")
    assert abs(out2.mean() - odds.interp(odds.ABSENCE["WR"], 1)) < 0.01
