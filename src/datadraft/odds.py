"""Monte Carlo playoff odds (phase 2): the rest of the regular season over the league's
real remaining matchups, and the same simulation with a trade applied.

Each simulated week, every player's score is drawn around his projection (a gamma
distribution with a per-position coefficient of variation), and every player can miss
the week at a per-position base rate on top of the availability rules already in his
projection (§5). Managers set lineups from projections, then swap in the best bench
player for anyone who turns out absent, so depth now has value: this is the §7
depth-as-insurance fix. Standings rank by wins, then points for; the top
`playoff_teams` make it.

Random numbers belong to (snapshot, week, player), not to a team, so the with- and
without-trade runs see identical player outcomes and their difference is precise.

SPREAD and ABSENCE are measured, not guessed: `datadraft calibrate` (calibrate.py)
compares Sleeper's past projections with what happened. Absence grows with how far
ahead a game is (a player healthy today is likelier to miss week 8 than week 1), so
ABSENCE holds (weeks ahead, rate) points, read with linear interpolation. A player
Questionable or Doubtful this week is the exception: his projection is already cut for
the designation (projections.py), so instead of a random absence on top he sits at his
designation's measured odds and otherwise plays around projection / those odds.

NBA leagues simulate every game rather than every week: each game's score is drawn
around its projection (NBA_SPREAD, tighter for bigger projections), a player can miss
any single game (NBA_ABSENCE, by days ahead),
and each game day's lineup is set from whoever is present. The current week starts
from the points Sleeper has already counted. Trade odds keep the old rosters for game
days before the trade would clear.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass, field

import numpy as np

from .lineup import NESTED_ORDER, SLOT_ELIGIBILITY, Candidate, optimal, starting_slots
from .projections import cell, designation, play_share, positions

SIMS = 2000
# Measured by `datadraft calibrate` on 2025 + 2026 weeks 1-12 (NFL, half-PPR) and the
# 2025-26 season + 2026-27 weeks 1-7 (NBA); rerun it after each season.
SPREAD = {"QB": 0.42, "RB": 0.60, "WR": 0.67, "TE": 0.74, "K": 0.58, "DEF": 0.86}
# (weeks ahead, probability of missing that week's game): injuries, benchings and
# releases among players who played the week before. Team defenses never miss.
ABSENCE = {
    "QB": ((1, 0.100), (2, 0.157), (3, 0.175), (4, 0.190), (6, 0.228), (8, 0.261)),
    "RB": ((1, 0.061), (2, 0.104), (3, 0.128), (4, 0.151), (6, 0.168), (8, 0.178)),
    "WR": ((1, 0.077), (2, 0.117), (3, 0.144), (4, 0.162), (6, 0.180), (8, 0.183)),
    "TE": ((1, 0.054), (2, 0.088), (3, 0.097), (4, 0.110), (6, 0.126), (8, 0.150)),
    "K": ((1, 0.029), (2, 0.059), (3, 0.083), (4, 0.100), (6, 0.118), (8, 0.140)),
    "DEF": ((1, 0.0),),
}
DEFAULT_SPREAD, DEFAULT_ABSENCE = 0.67, ABSENCE["WR"]
# (projected points, CV): one game's score; big projections vary less, relatively.
NBA_SPREAD = ((15, 0.56), (25, 0.40), (38, 0.31), (52, 0.26))
# (days ahead, probability of missing that game): rest days, injuries, benchings.
NBA_ABSENCE = ((2, 0.101), (7, 0.142), (16, 0.190), (33.5, 0.237), (60.5, 0.276))

def interp(table, x: float) -> float:
    """A (x, y) table read with linear interpolation, flat past either end. A bare
    number is a flat table."""
    if isinstance(table, (int, float)):
        return float(table)
    pts = sorted(table)
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def nba_spread(mu: float) -> float:
    return interp(NBA_SPREAD, mu)


@dataclass
class TeamOdds:
    roster_id: int
    wins: float  # current
    playoff: float  # probability, 0-1
    mean_wins: float  # projected final wins
    seeds: list  # probability of finishing 1st, 2nd, ... (len = number of teams)


@dataclass
class Odds:
    weeks: tuple  # simulated regular-season weeks
    sims: int
    playoff_teams: int
    teams: dict  # roster_id -> TeamOdds
    notes: list = field(default_factory=list)


@dataclass
class TradeOdds:
    before: Odds
    after: Odds
    me: int
    them: int

    def change(self, rid: int) -> float:
        return self.after.teams[rid].playoff - self.before.teams[rid].playoff


def schedule_from_matchups(by_week: dict) -> dict:
    """{week: Sleeper matchups list} -> {week: [(roster_a, roster_b), ...]}."""
    out = {}
    for week, rows in by_week.items():
        games: dict = {}
        for r in rows or []:
            if r.get("matchup_id") is not None:
                games.setdefault(r["matchup_id"], []).append(int(r["roster_id"]))
        out[int(week)] = sorted(tuple(sorted(g)) for g in games.values() if len(g) == 2)
    return out


def standings(snap) -> dict:
    """{roster_id: (wins, points for)} from Sleeper's roster settings; ties count half."""
    out = {}
    for r in snap.rosters:
        s = r.get("settings") or {}
        pf = float(s.get("fpts") or 0) + float(s.get("fpts_decimal") or 0) / 100
        out[int(r["roster_id"])] = (float(s.get("wins") or 0) + 0.5 * float(s.get("ties") or 0), pf)
    return out


def _pos(snap, pid: str) -> str:
    ps = sorted(positions(snap.players, pid))
    return ps[0] if ps else "?"


def _stream(seed: str, week: int, pid: str) -> np.random.Generator:
    digest = hashlib.sha256(f"{seed}|{week}|{pid}".encode()).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "little"))


class Draws:
    """Per (week, player): N drawn scores and an absence mask, made on first use."""

    def __init__(self, snap, matrix: dict, seed: str, sims: int):
        from .delta import week_over

        self.snap, self.matrix, self.seed, self.n = snap, matrix, seed, sims
        self._cache: dict = {}
        # weeks ahead count from the first week still to play (1 = that week)
        self.first = snap.current_week + (1 if week_over(snap) else 0)

    def get(self, week: int, pid: str) -> tuple[np.ndarray, np.ndarray]:
        key = (week, pid)
        if key not in self._cache:
            c = cell(self.matrix, week, pid)
            mu = c.points
            rng = _stream(self.seed, week, pid)
            pos = _pos(self.snap, pid)
            status = designation(c)
            plays = play_share(status, pos) if status else 1.0
            if status:
                # The projection already carries the designation's discount: he sits
                # with its measured odds instead, and plays around projection / odds,
                # so his expected points stay the projection's.
                mu = mu / plays if plays > 0 else 0.0
            if mu > 0:
                cv = SPREAD.get(pos, DEFAULT_SPREAD)
                k = 1 / cv ** 2
                pts = rng.gamma(k, mu / k, self.n)
            else:
                pts = np.zeros(self.n)
            ahead = max(1, week - self.first + 1)
            rate = 1 - plays if status else interp(ABSENCE.get(pos, DEFAULT_ABSENCE), ahead)
            absent = rng.random(self.n) < rate
            self._cache[key] = (pts, absent)
        return self._cache[key]

    def game(self, week: int, pid: str, day: str, mu: float) -> tuple[np.ndarray, np.ndarray]:
        """NBA: one game's draws. Not cached: rebuilt from the seed on demand (a season
        of games for a whole league would not fit in memory), so both runs of a trade
        comparison still see identical outcomes."""
        rng = _stream(self.seed, week, f"{pid}|{day}")
        if mu > 0:
            k = 1 / nba_spread(mu) ** 2
            pts = rng.gamma(k, mu / k, self.n)
        else:
            pts = np.zeros(self.n)
        ahead = max(1, (dt.date.fromisoformat(day) - self.snap.today).days)
        return pts, rng.random(self.n) < interp(NBA_ABSENCE, ahead)


def daily_scores(snap, matrix: dict, draws: Draws, players, week: int, slots: list,
                 early: tuple | None = None) -> np.ndarray:
    """NBA: N simulated week scores, summing each game day's lineup. `early` is
    (first day, players): before that day the team still has those players (a trade
    that hasn't cleared yet)."""
    from .lineup import _everyone_starts

    by_day: dict = {}
    for roster, keep in ((players, lambda d: early is None or d >= early[0]),
                         (early[1] if early else (), lambda d: d < early[0])):
        for p in roster:
            for day, mu in cell(matrix, week, p).days:
                if keep(day):
                    by_day.setdefault(day, []).append((p, mu))
    total = np.zeros(draws.n)
    for day, games in sorted(by_day.items()):
        games.sort()
        pids = [p for p, _ in games]
        proj = np.array([mu for _, mu in games])
        drawn = [draws.game(week, p, day, mu) for p, mu in games]
        pts = np.stack([d[0] for d in drawn], axis=1)
        out = np.stack([d[1] for d in drawn], axis=1)
        pos = [positions(snap.players, p) for p in pids]
        cands = [Candidate(p, pos[j], float(proj[j])) for j, p in enumerate(pids)]
        if _everyone_starts(cands, slots) is not None:
            total += (pts * ~out).sum(axis=1)  # any subset of a full lineup fits too
        else:
            total += _by_pattern(pids, proj, pts, out, pos, slots)
    return total


def _by_pattern(players, proj, pts, out, pos, slots) -> np.ndarray:
    """Solve each distinct absence pattern exactly, once."""
    patterns, which = np.unique(out, axis=0, return_inverse=True)
    chosen = np.zeros((len(patterns), len(players)))
    for i, pat in enumerate(patterns):
        cands = [Candidate(p, pos[j], 0.0 if gone else float(proj[j]))
                 for j, (p, gone) in enumerate(zip(players, pat))]
        _, lineup = optimal(cands, slots)
        for j, p in enumerate(players):
            chosen[i, j] = 1.0 if p in lineup else 0.0
    return (pts * chosen[which.ravel()] * ~out).sum(axis=1)


def team_scores(snap, matrix: dict, draws: Draws, players: list, week: int,
                slots: list) -> np.ndarray:
    """N simulated lineup scores for one roster-week. The lineup is set from projections
    with absent players unavailable (the manager knows who is out before kickoff)."""
    players = sorted(players)
    if not players:
        return np.zeros(draws.n)
    proj = np.array([cell(matrix, week, p).points for p in players])
    pts = np.stack([draws.get(week, p)[0] for p in players], axis=1)  # N x P
    out = np.stack([draws.get(week, p)[1] for p in players], axis=1)
    pos = [positions(snap.players, p) for p in players]
    if all(s in NESTED_ORDER for s in slots) and all(len(x) == 1 for x in pos):
        return _nested_scores(proj, pts, out, pos, slots)
    return _by_pattern(players, proj, pts, out, pos, slots)  # other layouts


def _nested_scores(proj, pts, out, pos, slots) -> np.ndarray:
    """lineup.optimal's nested greedy, vectorized over simulations: each slot, in nested
    order, takes the highest-projected eligible player who is present and unused."""
    n, p = pts.shape
    order = np.argsort(-proj, kind="stable")  # projection order, ties by player id
    proj, pts, out = proj[order], pts[:, order], out[:, order]
    pos = [pos[i] for i in order]
    used = np.zeros((n, p), dtype=bool)
    total = np.zeros(n)
    rows = np.arange(n)
    for slot in sorted(slots, key=NESTED_ORDER.index):
        elig = np.array([bool(x & SLOT_ELIGIBILITY[slot]) for x in pos])
        free = elig & (proj > 0) & ~out & ~used  # N x P
        has = free.any(axis=1)
        pick = free.argmax(axis=1)  # first free column = best projection
        used[rows[has], pick[has]] = True
        total += np.where(has, pts[rows, pick], 0.0)
    return total


def simulate(snap, matrix: dict, schedule: dict, rosters: dict, *, sims: int = SIMS,
             seed: str | None = None, draws: Draws | None = None, so_far: dict | None = None,
             early: tuple | None = None) -> Odds:
    """rosters: {roster_id: active player ids}. schedule: {week: [(a, b), ...]}.
    NBA: so_far = {roster_id: points already scored this week}; early = (first day,
    {roster_id: players}) for rosters that change on that day."""
    daily = snap.sport == "nba"
    playoff_start = int(snap.settings.get("playoff_week_start") or 15)
    teams = int(snap.settings.get("playoff_teams") or 0)
    from .delta import week_over  # local: delta imports projections, same as here

    first = snap.current_week + (1 if week_over(snap) else 0)
    weeks = tuple(w for w in range(first, playoff_start) if schedule.get(w))
    notes = []
    missing = [w for w in range(first, playoff_start) if not schedule.get(w)]
    if missing:
        notes.append(f"No matchups from Sleeper for week(s) {', '.join(map(str, missing))}; "
                     "those weeks are left out.")
    if not week_over(snap) and first in weeks and not daily:
        notes.append(f"Week {first} is simulated in full, ignoring points already scored.")
    so_far = (so_far or {}) if daily and first == snap.current_week else {}
    if so_far:
        notes.append(f"Week {first} starts from the points Sleeper has already counted; "
                     "only games still to tip off are simulated.")
    draws = draws or Draws(snap, matrix, seed or snap.snapshot_id, sims)
    n = draws.n
    rids = sorted(rosters)
    base = standings(snap)
    wins = {r: np.full(n, base.get(r, (0.0, 0.0))[0]) for r in rids}
    pf = {r: np.full(n, base.get(r, (0.0, 0.0))[1]) for r in rids}
    slots = starting_slots(snap.roster_positions)
    for w in weeks:
        if daily:
            scores = {r: daily_scores(snap, matrix, draws, rosters[r], w, slots,
                                      (early[0], early[1][r]) if early and r in early[1]
                                      else None)
                      + (so_far.get(r, 0.0) if w == snap.current_week else 0.0)
                      for r in rids}
        else:
            scores = {r: team_scores(snap, matrix, draws, list(rosters[r]), w, slots)
                      for r in rids}
        for a, b in schedule[w]:
            if a not in scores or b not in scores:
                continue
            sa, sb = scores[a], scores[b]
            wins[a] += (sa > sb) + 0.5 * (sa == sb)
            wins[b] += (sb > sa) + 0.5 * (sa == sb)
        for r in rids:
            pf[r] += scores[r]
    # Rank each simulation by wins, then points for (points for < 100k, so this is exact).
    key = np.stack([wins[r] * 1e5 + pf[r] for r in rids], axis=1)  # N x T
    order = np.argsort(-key, axis=1, kind="stable")
    rank = np.empty_like(order)
    rank[np.arange(n)[:, None], order] = np.arange(len(rids))
    out = {}
    for i, r in enumerate(rids):
        seeds = np.bincount(rank[:, i], minlength=len(rids)) / n
        out[r] = TeamOdds(r, base.get(r, (0.0, 0.0))[0],
                          float((rank[:, i] < teams).mean()) if teams else 0.0,
                          float(wins[r].mean()), [round(float(s), 4) for s in seeds])
    return Odds(weeks, n, teams, out, notes)


def with_trade(snap, matrix: dict, schedule: dict, rosters: dict, delta, *,
               sims: int = SIMS, so_far: dict | None = None) -> TradeOdds:
    """Odds without and with a trade (a delta.TradeDelta), on shared random draws.
    Forced drops come from the canonical §3 search the ruling used."""
    t = delta.trade
    after = dict(rosters)
    after[t.me] = (set(rosters[t.me]) - set(t.give) | set(t.get)) - set(delta.me.forced_drops)
    after[t.them] = (set(rosters[t.them]) - set(t.get) | set(t.give)) - set(delta.them.forced_drops)
    draws = Draws(snap, matrix, snap.snapshot_id, sims)
    early = None
    if snap.sport == "nba":
        from . import nba

        early = (nba.clears(snap).isoformat(),
                 {t.me: rosters[t.me], t.them: rosters[t.them]})
    return TradeOdds(simulate(snap, matrix, schedule, rosters, draws=draws, so_far=so_far),
                     simulate(snap, matrix, schedule, after, draws=draws, so_far=so_far,
                              early=early), t.me, t.them)
