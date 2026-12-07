"""Calibrate the playoff-odds priors (odds.SPREAD, ABSENCE and the NBA tables) against
what actually happened, from Sleeper's historical projections and stat lines.

Two quantities, measured the way odds.py uses them:

  Spread: for players who played, how far the actual score landed from the projection.
    The coefficient of variation is sqrt(sum (actual - projected)^2 / sum projected^2),
    which is what a gamma draw with that CV around the projection reproduces.
  Absence: of players who played (and were projected for real points) at some game,
    how often they did not play a later game their team played, by how far ahead that
    game was. Injuries, benchings and releases all count, because each scores zero.

Sleeper's stored past projections were updated up to kickoff, so a player ruled out
shows a zero projection or no row. That makes "projected but didn't play" nearly 0%
and useless for the question odds.py asks (will a player who looks fine today miss a
game N weeks out?), which is why absence is measured from games played instead.

Known noise: a player traded mid-season counts as absent when his old team plays and
he doesn't (rare); NFL players on a new team's bye week likewise.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import numpy as np

from .scoring import score

NFL_HORIZONS = (1, 2, 3, 4, 6, 8)  # weeks ahead
NBA_DAY_BINS = ((1, 3), (4, 10), (11, 21), (22, 45), (46, 75))  # days ahead, inclusive
NFL_FLOOR, NBA_FLOOR = 3.0, 10.0  # projected points to count toward the spread
NFL_BASE, NBA_BASE = 5.0, 10.0  # projected points for a game to start an absence chain
NBA_DEFAULT_SCORING = {"pts": 1, "reb": 1.2, "ast": 1.5, "stl": 3, "blk": 3, "to": -1,
                       "tpm": 0.5}
NBA_SPREAD_BINS = ((10, 20), (20, 30), (30, 45), (45, 999))
NFL_WEEKS = 18


@dataclass
class Rate:
    n: int = 0
    hits: int = 0

    @property
    def rate(self) -> float:
        return self.hits / self.n if self.n else 0.0


@dataclass
class Spread:
    projected: list = field(default_factory=list)
    actual: list = field(default_factory=list)

    def add(self, mu: float, act: float) -> None:
        self.projected.append(mu)
        self.actual.append(act)

    @property
    def n(self) -> int:
        return len(self.projected)

    @property
    def cv(self) -> float:
        mu, act = np.array(self.projected), np.array(self.actual)
        return float(np.sqrt(((act - mu) ** 2).sum() / (mu ** 2).sum())) if self.n else 0.0

    @property
    def bias(self) -> float:
        return float(np.mean(np.array(self.actual) - np.array(self.projected))) if self.n else 0.0


@dataclass
class Calibration:
    sport: str
    seasons: list  # [(season, weeks)]
    spread: dict  # key (position, or NBA projection bin) -> Spread
    absence: dict  # position ("ALL" for NBA) -> {horizon: Rate}
    horizon_unit: str  # "weeks" or "days"


def played(stats) -> bool:
    """Took the field: NFL `gp`, NBA minutes (`min`, or seconds `sp` in older seasons). Not `gms_active`: a player who dressed
    but never got a snap (a benched starter, an emergency QB) scored nothing."""
    s = stats or {}
    return bool(s.get("gp") or (s.get("min") or 0) > 0 or (s.get("sp") or 0) > 0)


def _points(stats, scoring, sport) -> float:
    s = stats or {}
    if scoring:
        return score(s, scoring)
    if sport == "nfl":
        return float(s.get("pts_half_ppr") or 0.0)
    return score(s, NBA_DEFAULT_SCORING)


def _position(row) -> str:
    return (row.get("player") or {}).get("position") or "?"


def _weeks(client, season: str, sport: str) -> list[int]:
    """Finished regular-season weeks: all of a past season, else up to last week."""
    state = client.state(sport).data or {}
    if str(state.get("season")) == str(season) and state.get("season_type") == "regular":
        return list(range(1, int(state.get("week") or 1)))
    if sport == "nfl":
        return list(range(1, NFL_WEEKS + 1))
    out, week = [], 1
    while week < 40:  # NBA weeks run until the projection feed is empty
        if not client.projections(season, week, "nba").data:
            break
        out.append(week)
        week += 1
    return out


def nfl(client, seasons: list[str], scoring: dict | None = None) -> Calibration:
    spread: dict = {}
    absence: dict = {}
    used = []
    for season in seasons:
        weeks = _weeks(client, season, "nfl")
        used.append((season, weeks))
        proj, actual, plays = {}, {}, {}
        for w in weeks:
            rows = client.projections(season, w).data or []
            proj[w] = {str(r["player_id"]): r for r in rows}
            plays[w] = {r.get("team") for r in rows if r.get("opponent")}
            actual[w] = {str(r["player_id"]): r for r in client.stats(season, w).data or []}
        for w in weeks:
            for pid, r in proj[w].items():
                mu = _points(r.get("stats"), scoring, "nfl")
                a = actual[w].get(pid)
                if not a or not played(a.get("stats")):
                    continue
                pos = _position(r)
                if mu >= NFL_FLOOR:
                    spread.setdefault(pos, Spread()).add(mu, _points(a.get("stats"), scoring, "nfl"))
                team = a.get("team") or r.get("team")
                if mu < NFL_BASE or not team:
                    continue
                for k in NFL_HORIZONS:
                    later = w + k
                    if later not in plays or team not in plays[later]:
                        continue  # season over, or a bye
                    rate = absence.setdefault(pos, {}).setdefault(k, Rate())
                    rate.n += 1
                    rate.hits += not played((actual[later].get(pid) or {}).get("stats"))
    return Calibration("nfl", used, spread, absence, "weeks")


def nba(client, seasons: list[str], scoring: dict | None = None) -> Calibration:
    spread: dict = {}
    absence: dict = {"ALL": {}}
    used = []
    for season in seasons:
        weeks = _weeks(client, season, "nba")
        used.append((season, weeks))
        proj, actual, games = {}, {}, {}
        for w in weeks:
            for r in client.projections(season, w, "nba").data or []:
                if r.get("date"):
                    proj[(str(r["player_id"]), r["date"])] = r
                    games.setdefault(r.get("team"), set()).add(r["date"])
            for r in client.stats(season, w, "nba").data or []:
                if r.get("date") and played(r.get("stats")):
                    actual[(str(r["player_id"]), r["date"])] = r
        by_team = {t: sorted(d) for t, d in games.items() if t}
        for (pid, day), r in proj.items():
            mu = _points(r.get("stats"), scoring, "nba")
            a = actual.get((pid, day))
            if not a or mu < NBA_FLOOR:
                continue
            for lo, hi in NBA_SPREAD_BINS:
                if lo <= mu < hi:
                    spread.setdefault((lo, hi), Spread()).add(
                        mu, _points(a.get("stats"), scoring, "nba"))
            team = a.get("team") or r.get("team")
            d0 = dt.date.fromisoformat(day)
            for later in by_team.get(team, ()):
                gap = (dt.date.fromisoformat(later) - d0).days
                b = next((b for b in NBA_DAY_BINS if b[0] <= gap <= b[1]), None)
                if b is None:
                    continue
                rate = absence["ALL"].setdefault(b, Rate())
                rate.n += 1
                rate.hits += (pid, later) not in actual
    return Calibration("nba", used, spread, absence, "days")


def run(client, sport: str, seasons: list[str], scoring: dict | None = None) -> Calibration:
    return (nba if sport == "nba" else nfl)(client, seasons, scoring)


# ---- rendering ----------------------------------------------------------------------

def _span(seasons) -> str:
    return ", ".join(f"{s} weeks {w[0]}-{w[-1]}" if w else f"{s} (no finished weeks)"
                     for s, w in seasons)


def render(cal: Calibration) -> str:
    from . import odds

    out = [f"# Odds calibration ({cal.sport.upper()}): {_span(cal.seasons)}\n"]
    out.append("## Spread: how far actual scores land from the projection\n")
    if cal.sport == "nfl":
        out += ["| Position | Player-weeks | Measured CV | In odds.py | Bias (actual - proj) |",
                "|---|---:|---:|---:|---:|"]
        for pos, s in sorted(cal.spread.items(), key=lambda kv: -kv[1].n):
            if s.n >= 30:
                now = odds.SPREAD.get(pos)
                out.append(f"| {pos} | {s.n} | {s.cv:.2f} | {'-' if now is None else f'{now:.2f}'}"
                           f" | {s.bias:+.2f} |")
    else:
        out += ["| Projected points | Games | Measured CV | In odds.py | Bias |",
                "|---|---:|---:|---:|---:|"]
        for (lo, hi), s in sorted(cal.spread.items()):
            mid = (lo + min(hi, 60)) / 2
            out.append(f"| {lo}-{hi if hi < 999 else '+'} | {s.n} | {s.cv:.2f} | "
                       f"{odds.nba_spread(mid):.2f} | {s.bias:+.2f} |")
    unit = cal.horizon_unit
    out.append(f"\n## Absence: played a game, then missed one N {unit} later\n")
    for pos, table in sorted(cal.absence.items(), key=lambda kv: -sum(r.n for r in kv[1].values())):
        if sum(r.n for r in table.values()) < 100:
            continue
        keys = sorted(table)
        out += [f"**{pos}**\n", "| " + unit.capitalize() + " ahead | " + " | ".join(
            _key(k) for k in keys) + " |", "|---|" + "---:|" * len(keys),
            "| Measured | " + " | ".join(f"{table[k].rate:.1%}" for k in keys) + " |",
            "| In odds.py | " + " | ".join(f"{_current(cal.sport, pos, k):.1%}" for k in keys)
            + " |", "| Sample | " + " | ".join(str(table[k].n) for k in keys) + " |", ""]
    out.append("## Suggested constants for odds.py\n")
    out.append("```python\n" + suggest(cal) + "\n```")
    return "\n".join(out) + "\n"


def _key(k) -> str:
    return f"{k[0]}-{k[1]}" if isinstance(k, tuple) else str(k)


def _center(k) -> float:
    return (k[0] + k[1]) / 2 if isinstance(k, tuple) else float(k)


def _current(sport, pos, k) -> float:
    from . import odds

    if sport == "nba":
        return odds.interp(odds.NBA_ABSENCE, _center(k))
    return odds.interp(odds.ABSENCE.get(pos, odds.DEFAULT_ABSENCE), _center(k))


def suggest(cal: Calibration) -> str:
    if cal.sport == "nba":
        spread = tuple((round((lo + min(hi, 60)) / 2), round(s.cv, 2))
                       for (lo, hi), s in sorted(cal.spread.items()))
        table = cal.absence["ALL"]
        absent = tuple((_center(k), round(table[k].rate, 3)) for k in sorted(table))
        return f"NBA_SPREAD = {spread}\nNBA_ABSENCE = {absent}"
    lines = ["SPREAD = {" + ", ".join(f'"{p}": {s.cv:.2f}' for p, s in
                                      sorted(cal.spread.items()) if s.n >= 100) + "}",
             "ABSENCE = {"]
    for pos, table in sorted(cal.absence.items()):
        if sum(r.n for r in table.values()) >= 300:
            pts = ", ".join(f"({k}, {table[k].rate:.3f})" for k in sorted(table))
            lines.append(f'    "{pos}": ({pts}),')
    return "\n".join(lines + ["}"])
