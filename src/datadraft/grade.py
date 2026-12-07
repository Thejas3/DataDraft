"""Ledger grading and band calibration (§9, §11; phase 2 per D22).

Each frozen trade ruling is scored on what actually happened. For every completed week
in its horizon, both sides' frozen rosters, with and without the trade, get a
hindsight-optimal lineup from actual points, so nobody's own lineup mistakes count.
realized delta = mean over those weeks of (with - without), set against the projected
delta frozen for the same weeks.

Grades, once at least MIN_WEEKS weeks are complete:
  ACCEPT correct if realized > 0; REJECT correct if realized <= 0;
  COUNTER graded like ACCEPT on the counteroffer's rosters;
  TOSS-UP reported as its realized delta only, never in accuracy.

NBA rulings are graded the way they were made: each completed game day gets its own
hindsight-optimal lineup from that day's actual stat lines, from the day the trade
would have cleared (stored with the ruling) on.

Calibration ignores right/wrong, and runs per sport: an NBA week's error is several
times an NFL week's, so one band for both would fit neither. It takes the per-week error (realized - projected) of
every graded ruling and suggests a band equal to that error's standard error at the
typical number of graded weeks: a delta smaller than that is inside the engine's noise.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field

from .lineup import Candidate, optimal
from .scoring import score

MIN_WEEKS = 4
MIN_RULINGS_TO_CALIBRATE = 5
GRADED = ("ACCEPT", "REJECT", "COUNTER")


@dataclass
class Grade:
    key: str
    verdict: str
    frozen_at: float
    give: list
    get: list
    status: str  # graded | pending | ungradable | not graded
    weeks: list = field(default_factory=list)  # completed horizon weeks scored
    projected: float = 0.0  # my side, pts/week over `weeks`, as frozen
    realized: float = 0.0
    them_projected: float = 0.0
    them_realized: float = 0.0
    errors: list = field(default_factory=list)  # per week: realized - projected (mine)
    correct: bool | None = None
    note: str = ""
    sport: str = "nfl"


@dataclass
class Report:
    grades: list
    correct: int
    graded: int  # ACCEPT/REJECT/COUNTER rulings with a grade
    band: float  # the band the rulings were made with (latest)
    suggested_band: float | None
    error_sd: float | None  # per-week error standard deviation
    typical_weeks: int | None
    calibration_note: str
    by_sport: dict = field(default_factory=dict)  # sport -> (band, sd, weeks, note)

    @property
    def accuracy(self) -> float | None:
        return self.correct / self.graded if self.graded else None


def week_points(stats_rows, scoring: dict) -> dict:
    """{player_id: actual fantasy points} for one week; no stat line scores 0."""
    return {str(r["player_id"]): score(r.get("stats") or {}, scoring) for r in stats_rows or []}


def lineup_points(roster: list, points: dict, ctx: dict) -> float:
    cands = [Candidate(p, frozenset(ctx["positions"].get(p) or ()), points.get(p, 0.0))
             for p in roster]
    return optimal(cands, ctx["slots"])[0]


def _per_week(side: dict, week: int) -> float:
    """Frozen projected delta for a week (keys are strings once stored as JSON)."""
    pw = side["per_week"]
    return float(pw[str(week)] if str(week) in pw else pw[week])


def _realized(side: dict, points: dict, ctx: dict) -> float:
    r = side["rosters"]
    if ctx.get("sport") == "nba":
        return daily_points(r["with"], points, ctx) - daily_points(r["without"], points, ctx)
    return lineup_points(r["with"], points, ctx) - lineup_points(r["without"], points, ctx)


def game_points(stats_rows, scoring: dict) -> dict:
    """NBA: {player_id: {date: actual points}} for one week; one row per game."""
    out: dict = {}
    for r in stats_rows or []:
        if r.get("date"):
            out.setdefault(str(r["player_id"]), {})[r["date"]] = \
                score(r.get("stats") or {}, scoring)
    return out


def daily_points(roster: list, games: dict, ctx: dict) -> float:
    """NBA: the sum of each game day's hindsight-optimal lineup, from ctx['from_day']."""
    start = ctx.get("from_day") or ""
    days = sorted({d for p in roster for d in (games.get(p) or {}) if d >= start})
    total = 0.0
    for day in days:
        cands = [Candidate(p, frozenset(ctx["positions"].get(p) or ()), games[p][day])
                 for p in roster if day in (games.get(p) or {})]
        total += optimal(cands, ctx["slots"])[0]
    return total


def grade_row(row: dict, points_for, state: dict, nba: tuple | None = None) -> Grade:
    """points_for(season, week, scoring) -> {pid: pts}; state: Sleeper's NFL state.
    nba: (games_for, NBA state), games_for(season, week, scoring) -> {pid: {date: pts}}."""
    t = row.get("trade") or {}
    names = (row.get("context") or {}).get("names") or {}
    g = Grade(row["key"], row["verdict"], row["frozen_at"],
              [names.get(p, p) for p in t.get("give", [])],
              [names.get(p, p) for p in t.get("get", [])], "not graded",
              sport=(row.get("context") or {}).get("sport", "nfl"))
    if row["verdict"] not in GRADED + ("TOSS-UP",) or not t:
        g.note = "INVALID and unsupported rulings aren't graded"
        return g
    use = row.get("counter") if row["verdict"] == "COUNTER" else t
    ctx = row.get("context")
    if not use or not ctx or "rosters" not in use["me"]:
        g.status, g.note = "ungradable", "frozen before rosters were stored in the ledger"
        return g
    if ctx.get("sport", "nfl") == "nba":
        if nba is None:
            g.status, g.note = "pending", "NBA results weren't loaded"
            return g
        points_for, state = nba
        completed = completed_weeks(state, ctx["season"], last=NBA_LAST_WEEK)
    else:
        completed = completed_weeks(state, ctx["season"])
    weeks = [w for w in use["weeks"] if w in completed]
    g.weeks = weeks
    if not weeks:
        g.status, g.note = "pending", "no completed weeks yet"
        return g
    me_real, them_real, me_proj, them_proj = [], [], [], []
    for w in weeks:
        pts = points_for(ctx["season"], w, ctx["scoring"])
        me_real.append(_realized(use["me"], pts, ctx))
        them_real.append(_realized(use["them"], pts, ctx))
        me_proj.append(_per_week(use["me"], w))
        them_proj.append(_per_week(use["them"], w))
    mean = lambda xs: round(sum(xs) / len(xs), 2)  # noqa: E731
    g.realized, g.projected = mean(me_real), mean(me_proj)
    g.them_realized, g.them_projected = mean(them_real), mean(them_proj)
    g.errors = [round(r - p, 2) for r, p in zip(me_real, me_proj)]
    if len(weeks) < MIN_WEEKS:
        g.status, g.note = "pending", f"{len(weeks)} of {MIN_WEEKS} weeks needed"
        return g
    g.status = "graded"
    if row["verdict"] == "TOSS-UP":
        g.note = "toss-ups are reported, not graded"
    elif row["verdict"] == "REJECT":
        g.correct = g.realized <= 0
    else:
        g.correct = g.realized > 0
    if row["verdict"] == "COUNTER":
        g.note = "graded on the counteroffer"
    return g


def calibrate(grades: list) -> tuple:
    """(suggested band, per-week error sd, typical weeks, note) from graded rulings."""
    done = [g for g in grades if g.status == "graded"]
    if len(done) < MIN_RULINGS_TO_CALIBRATE:
        return None, None, None, (f"{len(done)} graded ruling(s); calibration needs "
                                  f"{MIN_RULINGS_TO_CALIBRATE}")
    errs = [e for g in done for e in g.errors]
    sd = statistics.stdev(errs)
    n = int(statistics.median(len(g.weeks) for g in done))
    band = round(sd / math.sqrt(n), 1)
    return band, round(sd, 2), n, (f"per-week error sd {sd:.2f} over {len(errs)} weeks of "
                                    f"{len(done)} rulings; sd / sqrt({n})")


def grade_all(rows: list, points_for, state: dict, nba: tuple | None = None) -> Report:
    grades = [grade_row(r, points_for, state, nba) for r in rows]
    scored = [g for g in grades if g.correct is not None]
    band = rows[-1]["band"] if rows else 0.0
    sports = sorted({g.sport for g in grades}) or ["nfl"]
    by_sport = {sp: calibrate([g for g in grades if g.sport == sp]) for sp in sports}
    if len(sports) == 1:
        suggested, sd, n, note = by_sport[sports[0]]
    else:
        suggested, sd, n = None, None, None
        note = f"{' and '.join(s.upper() for s in sports)} rulings are calibrated separately"
    return Report(grades, sum(g.correct for g in scored), len(scored), band, suggested, sd,
                  n, note, by_sport)


def stats_source(client, sport: str = "nfl"):
    """points_for backed by Sleeper stats, fetched once per (season, week). NBA:
    {pid: {date: pts}} per game instead of {pid: pts}."""
    raw: dict = {}

    def points_for(season, week: int, scoring: dict) -> dict:
        if (season, week) not in raw:
            raw[(season, week)] = (client.stats(str(season), week, sport).data or []) \
                if sport != "nfl" else (client.stats(str(season), week).data or [])
        rows = raw[(season, week)]
        return game_points(rows, scoring) if sport == "nba" else week_points(rows, scoring)

    return points_for


NBA_LAST_WEEK = 26  # Sleeper's NBA regular season runs about 25 weeks


def completed_weeks(state: dict, season, last: int = 18) -> set:
    """Weeks whose games are all final, per Sleeper's state for the sport."""
    if str(state.get("season")) > str(season) or state.get("season_type") == "post":
        return set(range(1, last + 1))
    return set(range(1, int(state.get("week") or 1)))
