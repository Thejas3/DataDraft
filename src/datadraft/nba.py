"""NBA leagues (phase 2, trades first): Sleeper only, no nflverse build.

What differs from the NFL:
  - Sleeper projects every game, not every week: each row carries the game's date.
  - Lineups are set daily, so a team's week score is the sum over each day of that
    day's optimal lineup from the players with a game. delta.Evaluator does that when a
    week's cells carry per-game `days`; everything above it (rulings, counteroffers,
    the court, the ledger, the finder) works on week totals unchanged.
  - Slots: PG SG SF PF C, G (PG/SG), F (SF/PF), UTIL. Players are often eligible at two
    or three positions, so lineups use the exact solver.

Snapshots store trimmed copies of the players dump and the projection rows (only the
fields the engine reads) under ordinary payload keys, so they reload in file and
Postgres mode alike without the NFL daily build.

Availability (Sleeper cells already reflect most news): IR and Out For Season zero every
remaining game; Out zeroes the rest of the current week.

The matrix holds every game still to tip off (today's games that have started are
gone). Each Evaluator then starts counting at its own day: when a trade clears (today
+ the league's review days), when a waiver claim or free-agent add takes effect, or
today for start/sit.
"""

from __future__ import annotations

import datetime as dt
import json
from zoneinfo import ZoneInfo

from .projections import Cell
from .scoring import score

SLOTS = {"PG": {"PG"}, "SG": {"SG"}, "SF": {"SF"}, "PF": {"PF"}, "C": {"C"},
         "G": {"PG", "SG"}, "F": {"SF", "PF"}, "UTIL": {"PG", "SG", "SF", "PF", "C"}}
POSITIONS = ("PG", "SG", "SF", "PF", "C")
REQUIRED_KEYS = ("pts", "reb", "ast")
SEASON_OUT = {"IR", "OFS", "Out For Season"}
PLAYER_FIELDS = ("full_name", "first_name", "last_name", "position", "fantasy_positions",
                 "team", "injury_status", "injury_body_part", "injury_notes", "active",
                 "status")
DEFAULT_REVIEW_DAYS = 1
EASTERN = ZoneInfo("America/New_York")


def trim_players(raw: dict, keep: set) -> dict:
    """Active players plus anyone rostered, with only the fields the engine reads."""
    return {pid: {k: p.get(k) for k in PLAYER_FIELDS}
            for pid, p in (raw or {}).items()
            if p and (p.get("active") or pid in keep) and p.get("sport", "nba") == "nba"}


def trim_projections(rows: list) -> list:
    return [{"player_id": str(r["player_id"]), "date": r.get("date"), "week": r.get("week"),
             "team": r.get("team"), "stats": r.get("stats") or {}}
            for r in rows or [] if r.get("player_id") is not None and r.get("date")]


def flat_schedule(rows: list) -> list:
    """Sleeper's NBA schedule nests each side; flatten to the NFL row shape."""
    out = []
    for g in rows or []:
        home, away = g.get("home"), g.get("away")
        if isinstance(home, dict):
            home, away = home.get("team"), (away or {}).get("team")
        out.append({"week": g.get("week"), "date": g.get("date"), "home": home,
                    "away": away, "status": g.get("status"), "game_id": g.get("game_id")})
    return out


def build_snapshot(client, league_id: str, league, *, today: dt.date | None = None):
    """A Sleeper-only snapshot for an NBA league (league: the fetched league payload)."""
    from .snapshot import Snapshot, _iso, _transactions, save_manifest

    state = client.state("nba")
    rosters = client.rosters(league_id)
    users = client.users(league_id)
    season = str(league.data.get("season") or state.data.get("season"))
    current = int(state.data.get("display_week") or state.data.get("week") or 1)
    rostered = {p for r in rosters.data or [] for p in (r.get("players") or [])}
    players_raw = client.players("nba")
    schedule_raw = client.schedule(season, "nba")
    store = client.store
    players = trim_players(players_raw.data, rostered)
    schedule = flat_schedule(schedule_raw.data)
    shas = {"state": state.sha, "league": league.sha, "rosters": rosters.sha,
            "users": users.sha,
            "players": store.put("nba:players", _bytes(players), players_raw.fetched_at),
            "schedule": store.put(f"nba:schedule:{season}", _bytes(schedule),
                                  schedule_raw.fetched_at)}
    matchups = None
    if current > 1:
        matchups = client.matchups(league_id, current - 1)
        shas["matchups"] = matchups.sha
    txns = _transactions(client, league_id, current, shas)
    snap0 = Snapshot(season, current, dt.date.today(), league.data, rosters.data, users.data,
                     {}, {}, "", "")
    projections, times = {}, [players_raw.fetched_at]
    for week in range(current, snap0.last_week() + 1):
        p = client.projections(season, week, "nba")
        rows = trim_projections(p.data)
        projections[week] = rows
        shas[f"proj:{week}"] = store.put(f"nba:proj:{season}:{week}", _bytes(rows), p.fetched_at)
        times.append(p.fetched_at)
    snap = Snapshot(
        season=season, current_week=current,
        # Sleeper's NBA game dates are US Eastern: a UTC server would be a day ahead
        # every evening.
        today=today or dt.datetime.fromtimestamp(rosters.fetched_at, EASTERN).date(),
        league=league.data, rosters=rosters.data, users=users.data, players=players,
        projections=projections, build_as_of=_iso(min(times)),
        league_as_of=_iso(min(league.fetched_at, rosters.fetched_at)), payload_shas=shas,
        league_stale=league.stale or rosters.stale, schedule=schedule,
        matchups=matchups.data if matchups else [], transactions=txns)
    save_manifest(snap)
    return snap


def _bytes(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def clears(snap) -> dt.date:
    review = snap.settings.get("trade_review_days")
    review = DEFAULT_REVIEW_DAYS if review is None else int(review)
    return snap.today + dt.timedelta(days=review)


def project(snap) -> dict:
    """{week: {player_id: Cell}}; each cell's points are the total of its remaining games
    and its `days` hold (date, points) per game, after availability."""
    start = snap.today
    week_end = _week_end(snap)
    started = {(t, g["date"]) for g in snap.schedule
               if g.get("status") not in (None, "pre_game") and g.get("date")
               for t in (g.get("home"), g.get("away"))}
    out = {}
    for week, rows in sorted(snap.projections.items()):
        games: dict = {}
        for r in rows:
            day = r.get("date")
            if not day or dt.date.fromisoformat(day) < start:
                continue  # played already
            pid = r["player_id"]
            team = r.get("team") or (snap.players.get(pid) or {}).get("team")
            if (team, day) in started:
                continue  # tipped off: locked for today
            pts = round(score(r.get("stats") or {}, snap.scoring), 2)
            status = (snap.players.get(pid) or {}).get("injury_status")
            rule = ""
            if status in SEASON_OUT:
                pts, rule = 0.0, "IR: out"
            elif status == "Out" and week_end and dt.date.fromisoformat(day) <= week_end:
                pts, rule = 0.0, "Out this week"
            games.setdefault(pid, []).append((day, pts, rule))
        cells = {}
        for pid, gs in games.items():
            gs.sort()
            rule = next((g[2] for g in gs if g[2]), "")
            cells[pid] = Cell(round(sum(g[1] for g in gs), 2), "sleeper", rule,
                              days=tuple((d, p) for d, p, _ in gs))
        out[week] = cells
    return out


def _week_end(snap) -> dt.date | None:
    days = [dt.date.fromisoformat(g["date"]) for g in snap.schedule
            if int(g.get("week") or 0) == snap.current_week and g.get("date")]
    return max(days) if days else None


def first_week(snap, when: dt.date | None = None) -> int:
    """The current week counts while any of its games still to tip off are on or after
    `when` (default: the day a trade would clear)."""
    when = (when or clears(snap)).isoformat()
    games = [g for g in snap.schedule if int(g.get("week") or 0) == snap.current_week]
    if not games:
        return snap.current_week
    left = any(g.get("status") in (None, "pre_game") and (g.get("date") or "") >= when
               for g in games)
    return snap.current_week if left else snap.current_week + 1


def week_over(snap) -> bool:
    """No game left to tip off this week."""
    games = [g for g in snap.schedule if int(g.get("week") or 0) == snap.current_week]
    return bool(games) and all(g.get("status") not in (None, "pre_game") for g in games)


def lineup_day(snap) -> tuple[str, int]:
    """(date, week) of the next lineup to set: today while any of today's games has yet
    to tip off, else the next day with games."""
    today = snap.today.isoformat()
    days = sorted({(g["date"], int(g.get("week") or 0)) for g in snap.schedule
                   if g.get("date") and g["date"] >= today
                   and g.get("status") in (None, "pre_game")})
    return days[0] if days else (today, snap.current_week)


def game_today(snap, pid: str, day: str):
    team = (snap.players.get(pid) or {}).get("team")
    return next((g for g in snap.schedule if g.get("date") == day
                 and team in (g.get("home"), g.get("away"))), None)


def guard(snap, matrix: dict, week: int) -> None:
    from .projections import GuardError

    seen = set()
    for r in snap.projections.get(week) or []:
        seen.update((r.get("stats") or {}).keys())
    missing = [k for k in REQUIRED_KEYS if k not in seen]
    if missing and snap.projections.get(week):
        raise GuardError(f"Sleeper week {week} NBA projections are missing "
                         f"{', '.join(missing)}")


def unsupported(kind: str) -> str:
    return {"odds": "NBA playoff odds aren't supported yet (NBA covers trades, trade "
                    "ideas, waivers and start/sit for now)"}.get(kind, "")
