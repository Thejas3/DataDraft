"""Odds calibration: spread and absence measured from Sleeper history the way odds.py
uses them, and the horizon-dependent absence tables in the simulation."""

import numpy as np

from conftest import synthetic
from datadraft import calibrate, odds
from datadraft.ingest import Fetched
from datadraft.projections import project


class History:
    """A fake Sleeper client: {(season, week, sport): (projection rows, stat rows)}."""

    def __init__(self, data, state):
        self.data, self._state = data, state

    def state(self, sport="nfl"):
        return Fetched(self._state, "s", 0)

    def projections(self, season, week, sport="nfl"):
        return Fetched(self.data.get((season, week, sport), ([], []))[0], "p", 0)

    def stats(self, season, week, sport="nfl"):
        return Fetched(self.data.get((season, week, sport), ([], []))[1], "a", 0)


def nfl_row(pid, team, pts, pos="WR", opp="X", **stats):
    return {"player_id": pid, "team": team, "opponent": opp, "player": {"position": pos},
            "stats": {"pts_half_ppr": pts, **stats}}


def test_played_means_took_the_field():
    assert calibrate.played({"gp": 1}) and calibrate.played({"min": 12})
    assert calibrate.played({"sp": 400})  # older NBA seasons count seconds
    assert not calibrate.played({"gms_active": 1})  # dressed, never got a snap
    assert not calibrate.played({}) and not calibrate.played(None)


def test_interp_reads_tables_and_numbers():
    t = ((1, 0.1), (3, 0.3))
    assert odds.interp(t, 0) == 0.1 and odds.interp(t, 2) == 0.2 and odds.interp(t, 9) == 0.3
    assert odds.interp(0.05, 7) == 0.05


def test_nfl_absence_counts_later_games_the_team_played():
    # Week 1 both play; week 2 A misses a game his team played; week 3 is A's bye.
    weeks = {
        1: ([nfl_row("A", "T1", 10), nfl_row("B", "T2", 10)],
            [nfl_row("A", "T1", 12, gp=1), nfl_row("B", "T2", 8, gp=1)]),
        2: ([nfl_row("A", "T1", 0), nfl_row("B", "T2", 10)],
            [nfl_row("A", "T1", 0, gms_active=1), nfl_row("B", "T2", 10, gp=1)]),
        3: ([nfl_row("A", "T1", 10, opp=None), nfl_row("B", "T2", 10)],
            [nfl_row("B", "T2", 10, gp=1)]),
    }
    client = History({("2025", w, "nfl"): rows for w, rows in weeks.items()},
                     {"season": "2025", "week": 4, "season_type": "regular"})
    cal = calibrate.nfl(client, ["2025"])
    assert cal.seasons == [("2025", [1, 2, 3])]
    one = cal.absence["WR"][1]  # A w1->w2 missed; B w1->w2, w2->w3 played; A's bye skipped
    assert (one.n, one.hits) == (3, 1)
    assert (cal.absence["WR"][2].n, cal.absence["WR"][2].hits) == (1, 0)  # B w1->w3
    s = cal.spread["WR"]  # only games played: A w1, B w1-w3
    assert s.n == 4 and abs(s.cv - np.sqrt((4 + 4) / (100 * 4))) < 1e-9
    text = calibrate.render(cal)
    assert "Suggested constants" in text and "SPREAD = {" in text


def test_nba_absence_by_days_ahead():
    def row(pid, day, pts, **stats):
        return {"player_id": pid, "team": "T", "date": day, "stats": {"pts": pts, **stats}}

    proj = [row("A", d, 20) for d in ("2025-10-21", "2025-10-23", "2025-11-10")]
    stats = [row("A", "2025-10-21", 25, min=30), row("A", "2025-10-23", 0, min=0),
             row("A", "2025-11-10", 15, sp=1500)]
    client = History({("2025", 1, "nba"): (proj, stats)},
                     {"season": "2026", "week": 1, "season_type": "regular"})
    cal = calibrate.nba(client, ["2025"])
    near, mid = cal.absence["ALL"][(1, 3)], cal.absence["ALL"][(11, 21)]
    assert (near.n, near.hits) == (1, 1)  # 10-21 -> 10-23: missed
    assert (mid.n, mid.hits) == (1, 0)  # 10-21 -> 11-10, 20 days; 10-23 starts nothing
    assert cal.spread[(20, 30)].n == 2
    assert "NBA_ABSENCE = (" in calibrate.suggest(cal)


def test_absence_grows_with_weeks_ahead_in_the_simulation():
    snap = synthetic({1: ["WR1"]}, {"WR1": 10}, weeks=(9, 10, 11, 12))
    m = project(snap)
    saved = dict(odds.ABSENCE)
    try:
        odds.ABSENCE["WR"] = ((1, 0.0), (3, 1.0))
        d = odds.Draws(snap, m, "seed", 200)
        first = d.first
        assert not d.get(first, "WR1")[1].any()  # 1 week ahead: never absent
        assert d.get(first + 2, "WR1")[1].all()  # 3 weeks ahead: always absent
    finally:
        odds.ABSENCE.clear()
        odds.ABSENCE.update(saved)


def test_nba_spread_tightens_for_big_projections():
    assert odds.nba_spread(10) > odds.nba_spread(30) > odds.nba_spread(60)


def test_availability_multipliers_from_injury_reports():
    """Two healthy WRs who always play and score their average; a Questionable WR who
    sits once and plays once at half his average; a Doubtful WR who sits."""
    weeks = range(1, 5)
    names = {"H1": "G1", "H2": "G2", "Q": "G3", "D": "G4"}
    rosters = [{"gsis_id": g, "sleeper_id": p, "week": w, "status": "ACT", "position": "WR"}
               for p, g in names.items() for w in weeks]
    injuries = [{"gsis_id": "G3", "week": 3, "report_status": "Questionable"},
                {"gsis_id": "G3", "week": 4, "report_status": "Questionable"},
                {"gsis_id": "G4", "week": 3, "report_status": "Doubtful"},
                {"gsis_id": "G4", "week": 4, "report_status": "Doubtful"}]

    def pts(pid, w):
        if w < 3:
            return 10.0
        return {"Q": 5.0 if w == 4 else None, "D": None}.get(pid, 10.0)

    data = {}
    for w in weeks:
        stats = [{"player_id": p, "stats": {"gp": 1, "pts_half_ppr": pts(p, w)}}
                 for p in names if pts(p, w) is not None]
        proj = [{"player_id": p, "stats": {"pts_half_ppr": 10.0 if p != "Q" else 9.0}}
                for p in names if pts(p, w) is not None]
        data[("2024", w, "nfl")] = (proj, stats)
    client = History(data, {"season": "2026", "week": 1, "season_type": "regular"})
    av = calibrate.availability(client, [2024], tables=lambda s: (injuries, rosters))
    q, d = av.groups[("Questionable", "WR")], av.groups[("Doubtful", "WR")]
    assert (q.n, q.played, d.n, d.played) == (2, 1, 2, 0)
    assert av.baseline_mult("Questionable") == 0.25  # 5 of 20 expected points
    assert abs(av.sleeper_trim("Questionable") - 0.9) < 1e-9  # Sleeper cut him to 9
    # plays half as often; scores 5 of Sleeper's 9 vs healthy 10 of 10
    assert abs(av.sleeper_mult("Questionable") - 0.5 * 5 / 9) < 1e-9
    assert av.play_share("Questionable") == 0.5 and av.play_share("Doubtful") == 0.0
    assert av.baseline_mult("Doubtful") == 0.0
    text = calibrate.render_availability(av)
    assert "SLEEPER_MULT = {" in text and "| Questionable | ALL | 2 | 50% |" in text
