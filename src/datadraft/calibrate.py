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


# ---- availability multipliers (Open Question 2) ----------------------------------------

AVAIL_POSITIONS = ("QB", "RB", "WR", "TE", "K")
DESIGNATIONS = ("Healthy", "Questionable", "Doubtful", "Out")
TRAIL = 4  # games of a player's own recent scoring set his expectation
TRAIL_MIN = 5.0  # only players expected to score: trailing average at least this


@dataclass
class Group:
    """Player-weeks with one final injury-report status at one position."""
    n: int = 0
    played: int = 0
    actual: float = 0.0  # points scored (0 when he sat)
    trail: float = 0.0  # his trailing average going in
    # among those who played: Sleeper's final projection and the same trailing average
    proj_played: float = 0.0
    actual_played: float = 0.0
    trail_played: float = 0.0

    def add(self, trail: float, played: bool, actual: float, proj: float) -> None:
        self.n += 1
        self.trail += trail
        if played:
            self.played += 1
            self.actual += actual
            self.proj_played += proj
            self.actual_played += actual
            self.trail_played += trail

    def merge(self, other: Group) -> None:
        for f in self.__dataclass_fields__:
            setattr(self, f, getattr(self, f) + getattr(other, f))

    @property
    def play_rate(self) -> float:
        return self.played / self.n if self.n else 0.0


@dataclass
class Availability:
    seasons: list
    groups: dict  # (status, position) -> Group; position "ALL" for the total

    def baseline_mult(self, status: str, pos: str = "ALL") -> float:
        """Expected points vs a healthy player with the same recent scoring."""
        g, h = self.groups.get((status, pos)), self.groups.get(("Healthy", pos))
        if not g or not g.trail or not h or not h.actual:
            return 0.0
        return (g.actual / g.trail) / (h.actual / h.trail)

    def play_share(self, status: str, pos: str = "ALL") -> float:
        """How often players with this status played, relative to healthy players."""
        g, h = self.groups.get((status, pos)), self.groups.get(("Healthy", pos))
        if not g or not g.n or not h or not h.played:
            return 0.0
        return g.play_rate / h.play_rate

    def sleeper_trim(self, status: str, pos: str = "ALL") -> float:
        """How much Sleeper's final projection already cuts players with this status
        who went on to play, relative to healthy players (1.0 = no cut)."""
        g, h = self.groups.get((status, pos)), self.groups.get(("Healthy", pos))
        if not g or not g.trail_played or not h or not h.trail_played:
            return 1.0
        return (g.proj_played / g.trail_played) / (h.proj_played / h.trail_played)

    def sleeper_mult(self, status: str, pos: str = "ALL") -> float:
        """The multiplier for a Sleeper cell: the chance he plays and how he plays when
        he does, both relative to healthy players and to Sleeper's own projection."""
        g, h = self.groups.get((status, pos)), self.groups.get(("Healthy", pos))
        if not g or not g.n or not h or not h.played or not h.proj_played:
            return 0.0
        play = g.play_rate / h.play_rate
        if not g.played or not g.proj_played:
            return play
        return play * (g.actual_played / g.proj_played) / (h.actual_played / h.proj_played)


def nflverse_tables(season: int):
    """(injury reports, weekly rosters) for one regular season."""
    import nflreadpy
    import polars as pl

    inj = nflreadpy.load_injuries(season).filter(pl.col("game_type") == "REG")
    rw = nflreadpy.load_rosters_weekly(season).filter(pl.col("game_type") == "REG")
    return ([r for r in inj.select("gsis_id", "week", "report_status").iter_rows(named=True)],
            [r for r in rw.select("gsis_id", "sleeper_id", "week", "status", "position")
             .iter_rows(named=True)])


def availability(client, seasons: list[int], scoring: dict | None = None,
                 tables=nflverse_tables) -> Availability:
    """For every fantasy player on a team's active or game-day-inactive list with a
    real recent scoring average, his final injury-report status that week, whether he
    played, what he scored, and Sleeper's final projection.

    Players come from nflverse's weekly rosters, not Sleeper's projections, because
    Sleeper drops the projection row of a player once he is ruled out."""
    groups: dict = {}
    used = []
    for season in seasons:
        injuries, rosters = tables(int(season))
        sid = {r["gsis_id"]: str(r["sleeper_id"]) for r in rosters if r.get("sleeper_id")}
        status = {(sid[r["gsis_id"]], int(r["week"])): r["report_status"]
                  for r in injuries if r.get("gsis_id") in sid and r.get("report_status")}
        weeks = sorted({int(r["week"]) for r in rosters})
        used.append((str(season), weeks))
        by_week: dict = {}
        for r in rosters:
            if r.get("sleeper_id") and r["status"] in ("ACT", "INA") \
                    and r["position"] in AVAIL_POSITIONS:
                by_week.setdefault(int(r["week"]), set()).add((str(r["sleeper_id"]),
                                                               r["position"]))
        history: dict = {}
        for w in weeks:
            actual = {str(r["player_id"]): r.get("stats") or {}
                      for r in client.stats(str(season), w).data or []}
            proj = {str(r["player_id"]): r.get("stats") or {}
                    for r in client.projections(str(season), w).data or []}
            for pid, pos in sorted(by_week.get(w, ())):
                st = status.get((pid, w)) or "Healthy"
                past = history.get(pid, [])[-TRAIL:]
                if st not in DESIGNATIONS or len(past) < 2:
                    continue
                trail = sum(past) / len(past)
                if trail < TRAIL_MIN:
                    continue
                a = actual.get(pid)
                did = played(a)
                g = groups.setdefault((st, pos), Group())
                g.add(trail, did, _points(a, scoring, "nfl") if did else 0.0,
                      _points(proj.get(pid), scoring, "nfl"))
            for pid, a in actual.items():
                if played(a):
                    history.setdefault(pid, []).append(_points(a, scoring, "nfl"))
    for st in DESIGNATIONS:
        total = Group()
        for (s, _), g in list(groups.items()):
            if s == st:
                total.merge(g)
        groups[(st, "ALL")] = total
    return Availability(used, groups)


def render_availability(av: Availability) -> str:
    from . import projections

    out = [f"# Injury designations: {_span(av.seasons)}\n",
           "Players on the active or game-day inactive list with a trailing average of "
           f"{TRAIL_MIN:g}+ points, by final injury-report status. Multipliers compare "
           "expected points with healthy players' (same recent scoring).\n",
           "| Status | Position | Player-weeks | Played | Baseline mult | Sleeper already "
           "cuts | Sleeper mult | In use (baseline / Sleeper) |",
           "|---|---|---:|---:|---:|---:|---:|---:|"]
    for st in ("Questionable", "Doubtful", "Out"):
        for pos in ("ALL",) + AVAIL_POSITIONS:
            g = av.groups.get((st, pos))
            if not g or g.n < (1 if pos == "ALL" else 30):
                continue
            now = (f"{projections.multiplier(st, pos, 'baseline'):.2f} / "
                   f"{projections.multiplier(st, pos, 'sleeper'):.2f}"
                   if st != "Out" else "0 / 0")
            out.append(f"| {st} | {pos} | {g.n} | {g.play_rate:.0%} | "
                       f"{av.baseline_mult(st, pos):.2f} | "
                       f"{f'{1 - av.sleeper_trim(st, pos):.0%}' if g.played >= 10 else '-'} | "
                       f"{av.sleeper_mult(st, pos):.2f} | "
                       f"{now} |")
    h = av.groups.get(("Healthy", "ALL"))
    if h and h.n:
        out.append(f"\nHealthy players: {h.n} player-weeks, {h.play_rate:.0%} played.")
    out.append("\n## Suggested constants for projections.py\n")
    out.append("```python\n" + suggest_availability(av) + "\n```")
    return "\n".join(out) + "\n"


def suggest_availability(av: Availability, min_cases: int = 100) -> str:
    lines = []
    for name, fn in (("BASELINE_MULT", av.baseline_mult), ("SLEEPER_MULT", av.sleeper_mult),
                     ("PLAY_SHARE", av.play_share)):
        lines.append(f"{name} = {{")
        for st in ("Questionable", "Doubtful"):
            parts = [f'"ALL": {fn(st):.2f}']
            parts += [f'"{p}": {fn(st, p):.2f}' for p in AVAIL_POSITIONS
                      if (g := av.groups.get((st, p))) and g.n >= min_cases]
            lines.append(f'    "{st}": {{{", ".join(parts)}}},')
        lines.append("}")
    return "\n".join(lines)
