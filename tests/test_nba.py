"""NBA points leagues (phase 2, trades first): per-game projections, daily lineups,
multi-position eligibility, Sleeper-only snapshots."""

import datetime as dt
import json

import pytest

from test_pipeline import pg  # noqa: F401 - Postgres fixture

from datadraft import nba
from datadraft.delta import Evaluator
from datadraft.engine import evaluate
from datadraft.projections import project
from datadraft.snapshot import Snapshot

SLOTS = ["PG", "SG", "SF", "PF", "C", "G", "F", "UTIL", "BN", "BN", "BN"]
TODAY = "2026-12-07"  # a Monday: week 8 runs Dec 7-13
SCORING = {"pts": 1.0, "reb": 1.2, "ast": 1.5, "stl": 3.0, "blk": 3.0, "to": -1.0}
TEAMS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]


def games(team_days: dict, weeks=(8, 9)) -> list:
    """Schedule rows; team_days: {team: weekday offsets (0 = Monday) it plays}."""
    out = []
    for w in weeks:
        monday = dt.date.fromisoformat(TODAY) + dt.timedelta(days=7 * (w - 8))
        for team, days in team_days.items():
            for d in days:
                out.append({"week": w, "date": (monday + dt.timedelta(days=d)).isoformat(),
                            "home": team, "away": "ZZZ", "status": "pre_game"})
    return out


def league(rosters, players, team_days, *, status=None, weeks=(8, 9), settings=None):
    """players: {pid: (positions, team, points per game)}."""
    status = status or {}
    sched = games(team_days, weeks)
    pinfo = {pid: {"full_name": f"{pid} Hooper", "first_name": pid, "last_name": "Hooper",
                   "position": pos[0], "fantasy_positions": list(pos), "team": team,
                   "injury_status": status.get(pid), "active": True}
             for pid, (pos, team, _) in players.items()}
    projections = {}
    for w in weeks:
        rows = []
        for g in (x for x in sched if x["week"] == w):
            for pid, (_, team, ppg) in players.items():
                if team == g["home"]:
                    rows.append({"player_id": pid, "date": g["date"], "week": w, "team": team,
                                 "stats": {"pts": ppg, "reb": 0, "ast": 0}})
        projections[w] = rows
    lg = {"league_id": "hoops", "sport": "nba", "season": "2026", "roster_positions": SLOTS,
          "scoring_settings": SCORING,
          "settings": {"type": 0, "playoff_week_start": weeks[-1] + 1, "playoff_teams": 4,
                       "trade_deadline": 20, "trade_review_days": 0, **(settings or {})}}
    rs = [{"roster_id": rid, "owner_id": f"u{rid}", "players": list(ps), "reserve": [],
           "taxi": [], "starters": []} for rid, ps in rosters.items()]
    users = [{"user_id": f"u{rid}", "display_name": f"Hoops {rid}", "metadata": {}}
             for rid in rosters]
    return Snapshot("2026", 8, dt.date.fromisoformat(TODAY), lg, rs, users, pinfo, projections,
                    "2026-12-07T08:00Z", "2026-12-07T08:00Z",
                    {"nba": json.dumps([rosters, players, team_days, status], default=str)},
                    schedule=sched)


def test_week_is_the_sum_of_daily_lineups():
    # Two centers who never play the same day both start every game they play: the C
    # slot is free on each of their days. Weekly totals would bench one of them.
    players = {"C1": (["C"], "AAA", 30), "C2": (["C"], "BBB", 20)}
    snap = league({1: ["C1", "C2"]}, players, {"AAA": [0, 2], "BBB": [1, 3, 5]})
    m = project(snap)
    assert m[8]["C1"].points == 60 and [d for d, _ in m[8]["C1"].days] == \
        ["2026-12-07", "2026-12-09"]
    ev = Evaluator(snap, m, (8,))
    total, slots = ev.week(frozenset(["C1", "C2"]), 8)
    assert total == 60 + 60  # both centers, every game
    assert slots["C1"] in ("C", "UTIL")


def test_same_day_overflow_benches_the_worst():
    # Six guards on one day: eight starting slots, but only PG/SG/G/UTIL take guards.
    players = {f"G{i}": (["PG", "SG"], "AAA", 10 + i) for i in range(6)}
    snap = league({1: list(players)}, players, {"AAA": [2]})
    total, _ = Evaluator(snap, project(snap), (8,)).week(frozenset(players), 8)
    assert total == 15 + 14 + 13 + 12  # PG, SG, G, UTIL take the four best


def test_days_before_the_trade_clears_are_left_out():
    players = {"C1": (["C"], "AAA", 30)}
    snap = league({1: ["C1"]}, players, {"AAA": [0, 2, 4]}, settings={"trade_review_days": 3})
    m = project(snap)
    assert len(m[8]["C1"].days) == 3  # the matrix keeps every game still to come ...
    assert Evaluator(snap, m, (8,)).week(frozenset(["C1"]), 8)[0] == 30  # ... trades: Fri
    assert Evaluator(snap, m, (8,), from_day=TODAY).week(frozenset(["C1"]), 8)[0] == 90


def test_games_already_under_way_are_gone():
    players = {"C1": (["C"], "AAA", 30)}
    snap = league({1: ["C1"]}, players, {"AAA": [0, 2]})
    sched = [dict(g, status="in_game") if g["date"] == TODAY else g for g in snap.schedule]
    snap = Snapshot(**{**snap.__dict__, "schedule": sched})
    assert [d for d, _ in project(snap)[8]["C1"].days] == ["2026-12-09"]


def test_out_zeroes_this_week_and_ir_the_season():
    players = {"A": (["C"], "AAA", 30), "B": (["C"], "AAA", 30)}
    snap = league({1: ["A", "B"]}, players, {"AAA": [1]}, status={"A": "Out", "B": "IR"})
    m = project(snap)
    assert m[8]["A"].points == 0 and m[9]["A"].points == 30
    assert m[8]["B"].points == 0 and m[9]["B"].points == 0


def two_teams():
    # Team 1 has three centers and no forwards; team 2 the reverse. Swapping a center
    # for a forward helps both lineups.
    players = {"PG1": (["PG"], "AAA", 25), "SG1": (["SG"], "AAA", 22),
               "C1": (["C"], "AAA", 30), "C2": (["C"], "AAA", 28), "C3": (["C"], "AAA", 26),
               "PG2": (["PG"], "BBB", 24), "SG2": (["SG"], "BBB", 21),
               "SF2": (["SF", "PF"], "BBB", 27), "PF2": (["PF"], "BBB", 25),
               "F2": (["SF", "PF"], "BBB", 23), "C4": (["C"], "BBB", 20)}
    days = {"AAA": [0, 2, 4], "BBB": [0, 2, 4]}
    return league({1: ["PG1", "SG1", "C1", "C2", "C3"],
                   2: ["PG2", "SG2", "SF2", "PF2", "F2", "C4"]}, players, days)


def test_trade_ruling_on_daily_lineups():
    snap = two_teams()
    res = evaluate({"type": "trade", "text": "C3 Hooper for F2 Hooper"}, snap.snapshot_id,
                   snapshot=snap, use_court=False, freeze=False)
    d = res.ruling.delta
    assert res.ruling.verdict in ("ACCEPT", "COUNTER")
    assert d.me.delta > 0 and d.them.delta > 0
    assert d.weeks[0] == 8


def test_finder_runs_on_nba():
    snap = two_teams()
    res = evaluate({"type": "finder", "roster_id": 1}, snap.snapshot_id, snapshot=snap)
    assert res.finds is not None and res.finds.picks
    best = res.finds.picks[0]
    assert best.delta.me.delta > 0 and best.delta.them.delta > 0


def four_teams(points_so_far=None):
    """Four NBA teams, weeks 8-9 regular season (playoffs from 10): team 1 strongest,
    team 4 weakest. Matchups: 1v2 3v4 in week 8, 1v3 2v4 in week 9."""
    players, rosters = {}, {}
    for rid, ppg in ((1, 30), (2, 22), (3, 20), (4, 10)):
        ids = [f"T{rid}{pos}" for pos in ("PG", "SG", "SF", "PF", "C")]
        for pid, pos in zip(ids, ("PG", "SG", "SF", "PF", "C")):
            players[pid] = ([pos], "AAA", ppg)
        rosters[rid] = ids
    snap = league(rosters, players, {"AAA": [0, 2, 4]},
                  settings={"playoff_week_start": 10, "playoff_teams": 2})
    pts = points_so_far or {}
    schedule = {w: [{"roster_id": r, "matchup_id": m, "points": pts.get(r, 0) if w == 8 else 0}
                    for m, pair in enumerate(pairs, 1) for r in pair]
                for w, pairs in {8: [(1, 2), (3, 4)], 9: [(1, 3), (2, 4)]}.items()}
    return snap, schedule


def test_nba_odds_simulate_games():
    snap, schedule = four_teams()
    o = evaluate({"type": "odds", "schedule": schedule}, snap.snapshot_id, snapshot=snap).odds
    assert o.weeks == (8, 9) and abs(sum(t.playoff for t in o.teams.values()) - 2) < 1e-9
    assert o.teams[1].playoff > o.teams[2].playoff > o.teams[4].playoff
    assert o.teams[1].mean_wins > 1.8 and o.teams[4].mean_wins < 0.2
    assert not any("simulated in full" in n for n in o.notes)


def test_points_already_scored_count():
    # Team 4 is 400 points up in week 8 already: it wins that matchup every time.
    base, sched = four_teams()
    ahead, sched2 = four_teams({4: 400.0})
    a = evaluate({"type": "odds", "schedule": sched}, base.snapshot_id, snapshot=base).odds
    b = evaluate({"type": "odds", "schedule": sched2}, ahead.snapshot_id, snapshot=ahead).odds
    assert a.teams[4].mean_wins < 0.2 and b.teams[4].mean_wins >= 1.0
    assert b.teams[3].mean_wins < a.teams[3].mean_wins


def test_daily_scores_match_a_full_lineup_and_fall_back_when_crowded():
    import numpy as np

    from datadraft import odds
    from datadraft.lineup import starting_slots

    snap, _ = four_teams()
    m = project(snap)
    draws = odds.Draws(snap, m, "seed", 400)
    slots = starting_slots(snap.roster_positions)
    roster = [f"T1{p}" for p in ("PG", "SG", "SF", "PF", "C")]
    got = odds.daily_scores(snap, m, draws, roster, 8, slots)
    want = sum((lambda d: d[0] * ~d[1])(draws.game(8, p, day, 30))
               for p in roster for day, _ in m[8][p].days)
    assert np.allclose(got, want)  # five players, eight slots: everyone present starts
    # Four centers: only C and UTIL take them, so each day the two best present start.
    crowd = [f"T{r}C" for r in (1, 2, 3, 4)]
    many = odds.daily_scores(snap, m, draws, crowd, 8, slots)
    proj = {p: m[8][p].days[0][1] for p in crowd}
    for i in range(50):
        exact = 0.0
        for day, _ in m[8]["T1C"].days:
            present = [p for p in crowd if not draws.game(8, p, day, proj[p])[1][i]]
            best = sorted(present, key=lambda p: -proj[p])[:2]
            exact += sum(draws.game(8, p, day, proj[p])[0][i] for p in best)
        assert abs(many[i] - exact) < 1e-9


def test_nba_trade_odds_wait_for_the_trade_to_clear():
    def run(review_days):
        snap, schedule = four_teams()
        lg = dict(snap.league, settings=dict(snap.settings, trade_review_days=review_days))
        snap = Snapshot(**{**snap.__dict__, "league": lg,  # a new id: odds are cached by it
                           "payload_shas": {"nba": f"review{review_days}"}})
        res = evaluate({"type": "trade-odds", "text": "T2PG Hooper for T4PG Hooper",
                        "schedule": schedule}, snap.snapshot_id, snapshot=snap)
        to = res.trade_odds
        assert to.me == 2 and abs(sum(t.playoff for t in to.after.teams.values()) - 2) < 1e-9
        return to.after.teams[2].mean_wins - to.before.teams[2].mean_wins

    now, later = run(0), run(5)  # later: clears Saturday, after week 8's games
    assert now < later < 0  # team 2 still loses ground, but only from week 9


def free_agents():
    """Team 1: a full 13-man roster whose worst player is B3, a 5-ppg center. FA1 is a
    center who plays three games a week, FA2 a better one who plays once."""
    players = {"PG1": (["PG"], "AAA", 25), "SG1": (["SG"], "AAA", 22),
               "SF1": (["SF"], "AAA", 20), "PF1": (["PF"], "AAA", 20),
               "C1": (["C"], "AAA", 28), "G1": (["PG", "SG"], "AAA", 18),
               "F1": (["SF", "PF"], "AAA", 17), "U1": (["C"], "AAA", 16),
               "U2": (["SG"], "AAA", 15), "U3": (["PF"], "AAA", 14),
               "B1": (["PG"], "AAA", 13), "B2": (["SG"], "AAA", 12), "B3": (["C"], "AAA", 5),
               "FA1": (["C"], "BBB", 20), "FA2": (["C"], "CCC", 30)}
    mine = [p for p in players if not p.startswith("FA")]
    return league({1: mine, 2: []}, players, {"AAA": [0, 2, 4], "BBB": [1, 3, 5], "CCC": [6]})


def test_waivers_value_games_and_drop_the_least_used():
    snap = free_agents()
    res = evaluate({"type": "waiver", "roster_id": 1}, snap.snapshot_id, snapshot=snap)
    assert res.error is None or res.error == ""
    best = res.waivers.picks[0]
    # FA1's three games on AAA's off days beat FA2's single (better) game.
    assert best.add == "FA1" and best.drop == "B3" and best.status == "free agent"
    assert best.delta > 0


def test_recently_dropped_players_wait_a_day():
    snap = free_agents()
    snap = Snapshot(**{**snap.__dict__,
                       "league": dict(snap.league, settings=dict(snap.settings,
                                                                 waiver_clear_days=2)),
                       "transactions": [{"status": "complete", "drops": {"FA1": 2},
                                         "status_updated": 1796601600000}]})  # Dec 6
    res = evaluate({"type": "waiver", "roster_id": 1}, snap.snapshot_id, snapshot=snap)
    fa1 = next(p for p in res.waivers.picks if p.add == "FA1")
    assert fa1.status == "waivers"


def test_start_sit_sets_todays_lineup():
    # Monday: only AAA plays, so all 13 of team 1 have a game. B3 (5) sits in UTIL;
    # the best benched player who fits UTIL should replace him.
    snap = free_agents()
    slots = ["PG", "SG", "SF", "PF", "C", "G", "F", "UTIL", "BN", "BN", "BN"]
    current = ["PG1", "SG1", "SF1", "PF1", "C1", "G1", "F1", "B3"]
    res = evaluate({"type": "startsit", "roster_id": 1, "live": {"starters": current},
                    "now": 0}, snap.snapshot_id, snapshot=snap)
    s = res.startsit
    assert s.day == TODAY and s.week == 8
    assert s.start == ["U1"] and s.sit == ["B3"]  # U1 (C, 16) takes UTIL from B3 (5)
    assert s.gain == 11.0 and [p.slot for p in s.slots] == slots[:8]


def test_start_sit_keeps_players_already_in_a_game():
    snap = free_agents()
    sched = [dict(g, status="in_game") if g["date"] == TODAY and g["home"] == "AAA" else g
             for g in snap.schedule]
    snap = Snapshot(**{**snap.__dict__, "schedule": sched})
    current = ["PG1", "SG1", "SF1", "PF1", "C1", "G1", "F1", "B3"]
    res = evaluate({"type": "startsit", "roster_id": 1, "live": {"starters": current},
                    "now": 0}, snap.snapshot_id, snapshot=snap)
    s = res.startsit
    # Monday's AAA game tipped off, so this is Tuesday: nobody on AAA plays then.
    assert s.day == "2026-12-08"
    assert any("No games left today" in w for w in s.warnings)


def test_start_sit_locks_started_players_today():
    snap = free_agents()
    sched = list(snap.schedule) + [{"week": 8, "date": TODAY, "home": "BBB", "away": "YYY",
                                    "status": "in_game"}]
    snap = Snapshot(**{**snap.__dict__, "schedule": sched})
    rosters = [dict(r, players=r["players"] + ["FA1"]) if r["roster_id"] == 1 else r
               for r in snap.rosters]
    snap = Snapshot(**{**snap.__dict__, "rosters": rosters})
    current = ["PG1", "SG1", "SF1", "PF1", "C1", "G1", "F1", "FA1"]
    res = evaluate({"type": "startsit", "roster_id": 1, "live": {"starters": current},
                    "now": 0}, snap.snapshot_id, snapshot=snap)
    s = res.startsit
    assert s.day == TODAY
    util = next(p for p in s.slots if p.slot == "UTIL")
    assert util.player_id == "FA1" and util.locked and s.start == []


def test_category_leagues_are_refused():
    snap = two_teams()
    lg = dict(snap.league, scoring_settings={})
    snap = Snapshot(**{**snap.__dict__, "league": lg})
    res = evaluate({"type": "trade", "text": "C3 Hooper for F2 Hooper"}, snap.snapshot_id,
                   snapshot=snap, use_court=False, freeze=False)
    assert res.ruling.verdict == "UNSUPPORTED" and "category" in res.ruling.reason


def test_sleeper_payloads_are_trimmed_and_flattened():
    raw = [{"week": 1, "date": "2026-10-20", "status": "complete", "game_id": "g",
            "home": {"team": "DET", "points": 121}, "away": {"team": "MIL", "points": 113}}]
    assert nba.flat_schedule(raw) == [{"week": 1, "date": "2026-10-20", "home": "DET",
                                       "away": "MIL", "status": "complete", "game_id": "g"}]
    rows = nba.trim_projections([{"player_id": 7, "date": "2026-12-07", "week": 8,
                                  "team": "DEN", "stats": {"pts": 20}, "player": {"x": 1}},
                                 {"player_id": 8, "week": 8}])
    assert rows == [{"player_id": "7", "date": "2026-12-07", "week": 8, "team": "DEN",
                     "stats": {"pts": 20}}]
    ps = nba.trim_players({"1": {"active": True, "full_name": "A", "hashtag": "#a"},
                           "2": {"active": False, "full_name": "B"},
                           "3": {"active": False, "full_name": "C"}}, {"3"})
    assert set(ps) == {"1", "3"} and "hashtag" not in ps["1"]


def test_player_profile_counts_games():
    from datadraft.engine import player_profile

    snap = two_teams()
    prof = player_profile(snap, "F2")
    assert prof["projections"][0] == {"week": 8, "points": 69.0, "source": "sleeper",
                                      "availability": "", "approx": False, "games": 3}
    assert prof["estimated_return"] is None and prof["positions"] == ["PF", "SF"]


def test_court_prompt_names_the_sport():
    from datadraft import court

    snap = two_teams()
    res = evaluate({"type": "trade", "text": "C3 Hooper for F2 Hooper"}, snap.snapshot_id,
                   snapshot=snap, use_court=False, freeze=False)
    items = court.bundle(snap, res.matrix, res.ruling)
    assert court._prompt(snap, res.ruling, items).startswith("Sport: NBA")


def test_snapshot_round_trips_through_files(tmp_path, monkeypatch):
    from datadraft.ingest import PayloadStore

    monkeypatch.setenv("DATADRAFT_HOME", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    round_trip(PayloadStore(tmp_path))


def test_snapshot_round_trips_through_postgres(pg):
    """No daily build: every NBA payload lives in the payload store."""
    from datadraft import db

    round_trip(db.PgPayloadStore(pg))


def round_trip(store):
    """A Sleeper-only NBA snapshot reloads by id with no network."""
    from datadraft.ingest import Fetched, SleeperClient
    from datadraft.snapshot import load_snapshot

    src = two_teams()
    client = SleeperClient(store)
    t = 1796600000.0

    def put(key, obj):  # store like a real fetch, so the snapshot reloads offline
        return Fetched(obj, client.store.put(key, json.dumps(obj).encode(), t), t)

    raw_sched = [{"week": g["week"], "date": g["date"], "status": "pre_game", "game_id": str(i),
                  "home": {"team": g["home"]}, "away": {"team": g["away"]}}
                 for i, g in enumerate(src.schedule)]
    client.state = lambda sport="nfl": put("st", {"week": 8, "season": "2026"})
    client.league = lambda lid: put("lg", src.league)
    client.rosters = lambda lid: put("ro", src.rosters)
    client.users = lambda lid: put("us", src.users)
    client.players = lambda sport="nfl": Fetched(  # trimmed and stored by build_snapshot
        {**src.players, "old": {"active": False, "full_name": "Retired"}}, "pl", t)
    client.schedule = lambda season, sport="nfl": put("sc", raw_sched)
    client.matchups = lambda lid, w, **kw: put(f"m{w}", [])
    client.transactions = lambda lid, w, **kw: put(f"t{w}", [])
    client.projections = lambda season, w, sport="nfl": Fetched(
        [dict(r, player={"big": "blob"}) for r in src.projections.get(w, [])], f"p{w}", t)
    snap = nba.build_snapshot(client, "hoops", client.league("hoops"),
                              today=dt.date.fromisoformat(TODAY))
    assert "old" not in snap.players and snap.schedule[0]["home"] == "AAA"
    again = load_snapshot(snap.snapshot_id)
    assert again.sport == "nba" and again.projections == snap.projections
    a = evaluate({"type": "trade", "text": "C3 Hooper for F2 Hooper"}, snap.snapshot_id,
                 snapshot=snap, use_court=False, freeze=False)
    b = evaluate({"type": "trade", "text": "C3 Hooper for F2 Hooper"}, snap.snapshot_id,
                 use_court=False, freeze=False)
    assert a.ruling.delta.me.delta == b.ruling.delta.me.delta


# ---- grading -------------------------------------------------------------------------

GRADE_WEEKS = (8, 9, 10, 11)
NBA_DONE = {"season": "2026", "week": 12, "season_type": "regular"}


def graded_league(review_days=0):
    players = {"PG1": (["PG"], "AAA", 25), "C1": (["C"], "AAA", 30), "C2": (["C"], "AAA", 28),
               "C3": (["C"], "AAA", 26), "PG2": (["PG"], "BBB", 24),
               "F2": (["SF", "PF"], "BBB", 23), "PF2": (["PF"], "BBB", 25)}
    return league({1: ["PG1", "C1", "C2", "C3"], 2: ["PG2", "F2", "PF2"]}, players,
                  {"AAA": [0, 2, 4], "BBB": [0, 2, 4]}, weeks=GRADE_WEEKS,
                  settings={"trade_review_days": review_days})


def replay(snap, overrides=None):
    """games_for that replays the projections as actual box scores."""
    overrides = overrides or {}

    def games_for(season, week, scoring):
        out = {}
        for r in snap.projections.get(week, []):
            pts = overrides.get((r["player_id"], r["date"]), r["stats"]["pts"])
            out.setdefault(r["player_id"], {})[r["date"]] = float(pts)
        return out
    return games_for


def test_nba_rulings_grade_on_daily_box_scores():
    from datadraft import ledger
    from datadraft.engine import grade_ledger

    snap = graded_league()
    res = evaluate({"type": "trade", "text": "C3 Hooper for F2 Hooper"}, snap.snapshot_id,
                   snapshot=snap, use_court=False)
    (row,) = ledger.rows()
    assert row["context"]["sport"] == "nba" and row["context"]["from_day"] == TODAY
    rep = grade_ledger(None, state={}, nba=(replay(snap), NBA_DONE))
    (g,) = rep.grades
    assert g.status == "graded" and g.weeks == list(GRADE_WEEKS)
    side = res.ruling.delta.me  # frozen projection for the same weeks: 3 games x 23 a week
    assert g.realized == g.projected == 69.0 == side.after[8] - side.before[8]
    assert g.correct is True


def test_nba_grading_skips_days_before_the_trade_cleared():
    from datadraft import ledger
    from datadraft.engine import grade_ledger

    snap = graded_league(review_days=3)  # clears Thursday Dec 10
    evaluate({"type": "trade", "text": "C3 Hooper for F2 Hooper"}, snap.snapshot_id,
             snapshot=snap, use_court=False)
    (row,) = ledger.rows()
    assert row["context"]["from_day"] == "2026-12-10"
    base = grade_ledger(None, state={}, nba=(replay(snap), NBA_DONE)).grades[0]
    # F2 scoring 200 on Monday Dec 7, before the trade cleared, changes nothing.
    big = grade_ledger(None, state={},
                       nba=(replay(snap, {("F2", TODAY): 200}), NBA_DONE)).grades[0]
    assert big.realized == base.realized
    # ... while a bust after it does.
    bust = grade_ledger(None, state={},
                        nba=(replay(snap, {("F2", "2026-12-11"): 0}), NBA_DONE)).grades[0]
    assert bust.realized < base.realized


def test_nba_grading_waits_for_finished_weeks_and_loads_nba_results():
    from datadraft import ledger
    from datadraft.engine import grade_ledger

    snap = graded_league()
    evaluate({"type": "trade", "text": "C3 Hooper for F2 Hooper"}, snap.snapshot_id,
             snapshot=snap, use_court=False)
    assert ledger.rows()

    class Client:  # what grade_ledger asks Sleeper for when NBA rulings are present
        def __init__(self):
            self.calls = []

        def state(self, sport="nfl"):
            self.calls.append(("state", sport))
            return type("F", (), {"data": {"season": "2026", "week": 10}})()

        def stats(self, season, week, sport="nfl"):
            self.calls.append(("stats", week, sport))
            return type("F", (), {"data": [
                {"player_id": r["player_id"], "date": r["date"], "stats": r["stats"]}
                for r in snap.projections.get(week, [])]})()

    c = Client()
    (g,) = grade_ledger(c).grades
    assert g.status == "pending" and g.weeks == [8, 9]  # weeks 10-11 still to play
    assert ("state", "nba") in c.calls and ("stats", 8, "nba") in c.calls
    assert ("state", "nfl") not in c.calls
