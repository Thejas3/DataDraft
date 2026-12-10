"""datadraft CLI (Milestone 1).

  datadraft leagues <sleeper_username> [--season 2026]
  datadraft trade <league_id> "A, B for C" [--no-court] [--band 1.0]
  datadraft waivers <league_id> --team <username or roster number>
  datadraft startsit <league_id> --team <username or roster number>

With DATABASE_URL set (Milestone 2), rulings sit on the daily build in Postgres:
  datadraft db init                      create the tables
  datadraft pipeline [--league ID ...]   run the daily build (default: DATADRAFT_LEAGUES)
  datadraft status                       show the current build
  datadraft compare <league_id> [--weeks 6-8]   backtest Sleeper vs the baseline
  datadraft calibrate [--sport nba] [--season 2025 ...] [--league ID]
                                         measure the playoff-odds priors
  datadraft calibrate --availability     measure the Questionable/Doubtful multipliers
  datadraft serve [--port 8000]          the HTTP API (needs DATADRAFT_PASSPHRASE/SECRET)

"A, B for C" means you send A and B and receive C. Your team is whichever roster holds
A and B, so the same command works for anyone in the league."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

from . import db

from .engine import BAND, copy_dm, evaluate, grade_ledger, player_name, remaining_matchups
from .ingest import FetchError, PayloadStore, SleeperClient, data_dir
from .snapshot import NoBuild, build_snapshot


def make_client() -> SleeperClient:
    return SleeperClient(db.PgPayloadStore() if db.enabled() else PayloadStore(data_dir()))


def team_name(snap, roster_id: int) -> str:
    owner = next((r.get("owner_id") for r in snap.rosters if int(r["roster_id"]) == roster_id),
                 None)
    user = next((u for u in snap.users if u.get("user_id") == owner), {})
    return (user.get("metadata") or {}).get("team_name") or user.get("display_name") \
        or f"Roster {roster_id}"


def _names(snap, pids) -> str:
    return ", ".join(player_name(snap.players, p) for p in pids)


def _signed(x: float) -> str:
    return f"{x:+.1f}"


def _delta_table(snap, d) -> list[str]:
    them = team_name(snap, d.trade.them)
    lines = ["| | You | " + them + " |", "|---|---:|---:|",
             f"| Lineup change, pts/week | **{_signed(d.me.delta)}** | {_signed(d.them.delta)} |"]
    for w in d.weeks:
        lines.append(f"| Week {w} | {_signed(d.me.per_week[w])} | {_signed(d.them.per_week[w])} |")
    for who, side in (("You", d.me), (them, d.them)):
        if side.forced_drops:
            lines.append(f"\nForced drop ({who}, roster limit): {_names(snap, side.forced_drops)}")
    return lines


def render(result) -> str:
    snap, r = result.snapshot, result.ruling
    out = []
    if result.error:
        return f"# Trade Court: paused\n\n{result.error}\n"
    out.append(f"# Trade Court: {r.verdict}\n")
    if r.reason:
        out.append(f"{r.reason}\n")
    meta = (f"Snapshot `{snap.snapshot_id}` · projections as of {snap.build_as_of} · "
            f"rosters as of {snap.league_as_of}")
    if r.delta is None:
        out.append(meta)
        return "\n".join(out) + "\n"
    d = r.delta
    out.append(f"**You send:** {_names(snap, d.trade.give)}  \n"
               f"**You get:** {_names(snap, d.trade.get)} (from {team_name(snap, d.trade.them)})  \n"
               f"Weeks {d.weeks[0]}-{d.weeks[-1]} · band ±{r.band:.1f} pts/week  \n{meta}\n")
    out.append("## The numbers\n")
    out += _delta_table(snap, d)
    out.append(f"\nThey'd likely say {'yes' if d.them.delta > 0 else 'no'}.")
    if r.counter:
        c = r.counter
        out.append("\n## Counteroffer\n")
        out.append(f"**Send:** {_names(snap, c.trade.give)}  \n**Ask for:** {_names(snap, c.trade.get)}\n")
        out += _delta_table(snap, c)
        out.append(f"\n**Copy DM:** {copy_dm(snap, c)}")
    ct = result.court
    if ct:
        for section, title in (("for", "For"), ("against", "Against"), ("rationale", "Why")):
            args = ct.arguments.get(section) or []
            if args:
                out.append(f"\n## {title}\n")
                out += [f"- {a.text} `{' '.join(a.evidence_ids)}`" for a in args]
        if ct.notice:
            out.append(f"\n> {ct.notice}")
    for n in r.notes:
        out.append(f"\n> {n}")
    if result.ledger_key:
        out.append(f"\nFrozen in the ledger as `{result.ledger_key}`.")
    return "\n".join(out) + "\n"


def _chip(c) -> str:
    bits = [c.source] + ([c.availability] if c.availability else []) + \
        (["approx. scoring"] if getattr(c, "approx", False) else [])
    return "`" + " · ".join(b for b in bits if b) + "`"


def find_roster(snap, client, team: str) -> int | None:
    """A roster number, a Sleeper username/display name, or a team name."""
    if team.isdigit() and any(int(r["roster_id"]) == int(team) for r in snap.rosters):
        return int(team)
    key = team.strip().lower()
    uid = next((u["user_id"] for u in snap.users
                if key in {str(u.get("display_name", "")).lower(),
                           str((u.get("metadata") or {}).get("team_name", "")).lower()}), None)
    if uid is None:
        try:
            uid = (client.user(team).data or {}).get("user_id")
        except FetchError:
            uid = None
    for r in snap.rosters:
        if uid and (r.get("owner_id") == uid or uid in (r.get("co_owners") or [])):
            return int(r["roster_id"])
    return None


def render_waivers(result) -> str:
    snap, w = result.snapshot, result.waivers
    if result.error:
        return f"# Waivers: unavailable\n\n{result.error}\n"
    me = team_name(snap, w.roster_id)
    out = [f"# Waivers: {me}\n",
           f"Weeks {w.weeks[0]}-{w.weeks[-1]} · {w.considered} free agents beat someone on "
           f"your roster at their position · projections as of {snap.build_as_of} · "
           f"rosters as of {snap.league_as_of}\n"]
    if not w.picks:
        out.append(f"No free agent beats your bench right now (checked {snap.league_as_of}).")
    else:
        out += ["| Add | Drop | Lineup change, pts/week | Status |", "|---|---|---:|---|"]
        for p in w.picks:
            drop = player_name(snap.players, p.drop) if p.drop else "(open roster spot)"
            status = "Waivers: best add if you win the claim" if p.status == "waivers" \
                else "Free agent"
            out.append(f"| {player_name(snap.players, p.add)} | {drop} | "
                       f"**{_signed(p.delta)}** | {status} |")
        top = w.picks[0]
        out.append(f"\nTop pick, by week: " + ", ".join(
            f"wk {wk} {_signed(v)}" for wk, v in top.side.per_week.items()))
    for n in result.notes:
        out.append(f"\n> {n}")
    return "\n".join(out) + "\n"


def render_startsit(result) -> str:
    snap, s = result.snapshot, result.startsit
    if result.error:
        return f"# Start/Sit: unavailable\n\n{result.error}\n"
    when_ = f"{s.day} (week {s.week})" if s.day else f"week {s.week}"
    out = [f"# Start/Sit: {team_name(snap, s.roster_id)}, {when_}\n",
           "| Slot | Player | Pts | Evidence |", "|---|---|---:|---|"]
    for p in s.slots:
        if not p.player_id:
            out.append(f"| {p.slot} | (empty) | 0.0 | |")
            continue
        name = player_name(snap.players, p.player_id)
        if p.locked:
            ev = "`in game`" if s.day else f"`actual · {s.live_as_of}`"
            out.append(f"| {p.slot} | {name} LOCKED | {p.points:.1f} | {ev} |")
        else:
            c = result.matrix.get(s.week, {}).get(p.player_id)
            out.append(f"| {p.slot} | {name} | {p.points:.1f} | {_chip(c) if c else ''} |")
    if s.start or s.sit:
        out.append(f"\n**Start** {_names(snap, s.start) or '(nobody)'}; **sit** "
                   f"{_names(snap, s.sit) or '(nobody)'}: {_signed(s.gain)} projected pts.")
    else:
        out.append("\nYour current lineup is already the best one.")
    locked_note = "players already in a game count zero" if s.day else \
        "locked players at actual points"
    out.append(f"\nProjected total {s.total:.1f} ({locked_note}). "
               f"Statuses as of {snap.build_as_of}; live scores as of {s.live_as_of}.")
    for wmsg in s.warnings + result.notes:
        out.append(f"\n> {wmsg}")
    return "\n".join(out) + "\n"


def _print_preview(snap) -> None:
    if snap.preview:
        print(f"> {snap.preview}\n")


def _roster_cmd(args, kind: str) -> int:
    import time as _time

    client = make_client()
    try:
        snap = build_snapshot(client, args.league_id)
    except FetchError as e:
        print(f"Can't reach Sleeper right now: {e}. Try again shortly.", file=sys.stderr)
        return 2
    except NoBuild as e:
        print(f"No projections to work from: {e}.", file=sys.stderr)
        return 2
    if not snap.league:
        print(f"No Sleeper league with id {args.league_id}.", file=sys.stderr)
        return 1
    _print_preview(snap)
    rid = find_roster(snap, client, args.team)
    if rid is None:
        teams = ", ".join(f"{r['roster_id']} {team_name(snap, int(r['roster_id']))}"
                          for r in snap.rosters)
        print(f"No team matches {args.team!r}. Rosters: {teams}", file=sys.stderr)
        return 1
    action = {"type": kind, "roster_id": rid}
    if kind == "startsit":
        live = client.matchups(args.league_id, snap.current_week)
        action |= {"live": next((m for m in live.data or [] if int(m["roster_id"]) == rid), {}),
                   "live_as_of": dt.datetime.fromtimestamp(live.fetched_at, dt.UTC)
                   .strftime("%Y-%m-%dT%H:%MZ"), "now": _time.time()}
    result = evaluate(action, snap.snapshot_id, snapshot=snap)
    show = {"waiver": render_waivers, "finder": render_finds}.get(kind, render_startsit)
    print(show(result))
    return 3 if result.error else 0


def render_finds(result) -> str:
    snap, f = result.snapshot, result.finds
    if result.error:
        return f"# Trade ideas: unavailable\n\n{result.error}\n"
    me = team_name(snap, f.roster_id)
    needs = ", ".join(f.needs) or "none"
    out = [f"# Trade ideas: {me}\n",
           f"Your weak spots: {needs}. {f.scanned} of {f.considered} candidate trades "
           f"checked in full · weeks {f.weeks[0]}-{f.weeks[-1]} · projections as of "
           f"{snap.build_as_of}\n"]
    if not f.picks:
        out.append("No trade found that helps both lineups. Try again after waivers or "
                   "injuries shake things up.")
    else:
        out += ["| You send | You get | From | You, pts/week | They, pts/week |",
                "|---|---|---|---:|---:|"]
        for p in f.picks:
            t = p.trade
            out.append(f"| {', '.join(player_name(snap.players, x) for x in t.give)} | "
                       f"{', '.join(player_name(snap.players, x) for x in t.get)} | "
                       f"{team_name(snap, t.them)} | **{_signed(p.delta.me.delta)}** | "
                       f"{_signed(p.delta.them.delta)} |")
        out.append("\nBoth lineups gain in every idea above. Run `datadraft trade` on one "
                   "for the full ruling and arguments.")
        if any(len(p.trade.give) != len(p.trade.get) for p in f.picks):
            out.append("\n> Depth-as-insurance not modeled (v1): uneven trades lean toward "
                       "the side consolidating talent.")
    for n in result.notes:
        out.append(f"\n> {n}")
    return "\n".join(out) + "\n"


def _pct(x: float) -> str:
    return f"{x:.0%}" if 0.005 <= x <= 0.995 or x in (0, 1) else ("<1%" if x < 0.5 else ">99%")


def render_odds(result) -> str:
    snap, o = result.snapshot, result.odds
    if result.error:
        return f"# Playoff odds: unavailable\n\n{result.error}\n"
    out = [f"# Playoff odds\n",
           f"{o.sims:,} simulated seasons over weeks {o.weeks[0]}-{o.weeks[-1]} · top "
           f"{o.playoff_teams} make the playoffs · projections as of {snap.build_as_of}\n",
           "| Team | Wins now | Projected wins | Playoffs | Top seed |", "|---|---:|---:|---:|---:|"]
    for t in sorted(o.teams.values(), key=lambda t: (-t.playoff, -t.mean_wins, t.roster_id)):
        out.append(f"| {team_name(snap, t.roster_id)} | {t.wins:g} | {t.mean_wins:.1f} | "
                   f"**{_pct(t.playoff)}** | {_pct(t.seeds[0])} |")
    for n in o.notes + result.notes:
        out.append(f"\n> {n}")
    return "\n".join(out) + "\n"


def render_trade_odds(result) -> str:
    snap, to = result.snapshot, result.trade_odds
    if to is None:
        return render(result)
    out = [f"# Playoff odds with {result.ruling.verdict.lower()} trade\n",
           "| Team | Without | With | Change |", "|---|---:|---:|---:|"]
    for rid in (to.me, to.them):
        b, a = to.before.teams[rid].playoff, to.after.teams[rid].playoff
        out.append(f"| {team_name(snap, rid)} | {_pct(b)} | **{_pct(a)}** | "
                   f"{(a - b) * 100:+.0f} pts |")
    absences = ("players miss games at rates measured from past seasons, and the old "
                "rosters play until the trade clears" if snap.sport == "nba"
                else "players miss weeks at rates measured from past seasons")
    out.append(f"\nSame {to.before.sims:,} simulated seasons both ways; {absences}, so bench "
               "depth counts.")
    for n in to.before.notes:
        out.append(f"\n> {n}")
    return "\n".join(out) + "\n"


def cmd_odds(args) -> int:
    client = make_client()
    try:
        snap = build_snapshot(client, args.league_id)
        sched = remaining_matchups(client, snap)
    except FetchError as e:
        print(f"Can't reach Sleeper right now: {e}. Try again shortly.", file=sys.stderr)
        return 2
    except NoBuild as e:
        print(f"No projections to work from: {e}.", file=sys.stderr)
        return 2
    _print_preview(snap)
    if args.trade:
        result = evaluate({"type": "trade-odds", "text": args.trade, "schedule": sched},
                          snap.snapshot_id, snapshot=snap)
        print(render_trade_odds(result))
    else:
        result = evaluate({"type": "odds", "schedule": sched}, snap.snapshot_id, snapshot=snap)
        print(render_odds(result))
    return 3 if result.error else 0


def cmd_find(args) -> int:
    return _roster_cmd(args, "finder")


def cmd_waivers(args) -> int:
    return _roster_cmd(args, "waiver")


def cmd_startsit(args) -> int:
    return _roster_cmd(args, "startsit")


def cmd_leagues(args) -> int:
    client = make_client()
    user = client.user(args.username).data
    if not user:
        print(f"No Sleeper user named {args.username!r}.", file=sys.stderr)
        return 1
    found = False
    for sport in ("nfl", "nba"):
        season = args.season or str(client.state(sport).data.get("season"))
        for lg in client.leagues(user["user_id"], season, sport).data or []:
            found = True
            print(f"{lg['league_id']}  {lg.get('name', '')}  ({lg.get('total_rosters')} teams, "
                  f"{sport.upper()} {season})")
    if not found:
        print(f"{args.username} has no NFL or NBA leagues this season.")
    return 0


def cmd_trade(args) -> int:
    client = make_client()
    try:
        snap = build_snapshot(client, args.league_id)
    except FetchError as e:
        print(f"Can't reach Sleeper right now: {e}. Try again shortly.", file=sys.stderr)
        return 2
    except NoBuild as e:
        print(f"No projections to rule on: {e}.", file=sys.stderr)
        return 2
    if not snap.league:
        print(f"No Sleeper league with id {args.league_id}.", file=sys.stderr)
        return 1
    _print_preview(snap)
    result = evaluate({"type": "trade", "text": args.trade}, snap.snapshot_id, snapshot=snap,
                      band=args.band, use_court=not args.no_court)
    print(render(result))
    return 3 if result.error else 0


def _need_db() -> bool:
    if not db.enabled():
        print("Set DATABASE_URL first (docker compose up -d, then see README).", file=sys.stderr)
        return False
    return True


def cmd_db(args) -> int:
    if not _need_db():
        return 1
    db.init()
    print("Tables are ready.")
    return 0


def cmd_pipeline(args) -> int:
    from .pipeline import BuildError, NothingToBuild, run_daily

    if not _need_db():
        return 1
    leagues = args.league or [x for x in os.environ.get("DATADRAFT_LEAGUES", "").split(",") if x]
    db.init()
    try:
        rep = run_daily(db.conn(), make_client(), leagues)
    except NothingToBuild as e:
        print(f"Nothing to build: {e}.")
        return 0
    except (BuildError, FetchError) as e:
        print(f"Build not published, the previous one stays current: {e}", file=sys.stderr)
        return 2
    print(f"Published build {rep.build_id} (weeks {rep.weeks[0]}-{rep.weeks[-1]})")
    print(f"  players {rep.counts['players']}, projection rows {rep.counts['projection_rows']}, "
          f"stats {rep.counts['projection_stats']}")
    print("  nflverse " + ", ".join(f"{k} {v}" for k, v in rep.counts["nflverse"].items()))
    print(f"  rostered players with no nflverse match: {len(rep.unmatched)}")
    for lid, g in rep.guard.items():
        print(f"  guard {lid}: {g}")
    for lid, why in rep.skipped.items():
        print(f"  skipped {lid}: {why}")
    print("  pruned " + ", ".join(f"{k} {v}" for k, v in rep.pruned.items()))
    return 0


def cmd_status(args) -> int:
    if not _need_db():
        return 1
    row = db.conn().execute(
        "select b.build_id, b.as_of, b.weeks, b.guard, b.counts, c.flipped_at, "
        "(select count(*) from builds), (select count(*) from ledger) "
        "from current_build c join builds b using (build_id)").fetchone()
    if row is None:
        print("No build published yet. Run `datadraft pipeline --league <league_id>`.")
        return 1
    bid, as_of, weeks, guard, counts, flipped, n_builds, n_ledger = row
    age_h = (dt.datetime.now(dt.UTC).timestamp() - as_of) / 3600
    print(f"Current build {bid}, data as of "
          f"{dt.datetime.fromtimestamp(as_of, dt.UTC):%Y-%m-%d %H:%MZ} ({age_h:.1f} h ago"
          f"{', STALE' if age_h > 30 else ''}), weeks {weeks[0]}-{weeks[-1]}")
    print(f"  players {counts.get('players')}, unmatched rostered "
          f"{counts.get('unmatched_rostered')}; {n_builds} builds kept; {n_ledger} rulings frozen")
    for lid, g in guard.items():
        print(f"  guard {lid}: {g}")
    return 0


def cmd_compare(args) -> int:
    from .backtest import compare
    from .backtest import render as render_backtest

    if not _need_db():
        return 1
    client = make_client()
    try:
        snap = build_snapshot(client, args.league_id)
    except (FetchError, NoBuild) as e:
        print(f"Can't build a snapshot: {e}", file=sys.stderr)
        return 2
    if not snap.league:
        print(f"No Sleeper league with id {args.league_id}.", file=sys.stderr)
        return 1
    lo, _, hi = args.weeks.partition("-")
    weeks = list(range(int(lo), int(hi or lo) + 1))
    if weeks[-1] >= snap.current_week:
        print(f"Week {weeks[-1]} isn't finished yet (current week {snap.current_week}).",
              file=sys.stderr)
        return 1
    print(render_backtest(compare(snap, client, weeks)))
    return 0


def cmd_calibrate(args) -> int:
    from .calibrate import availability, render_availability
    from .calibrate import render as render_calibration
    from .calibrate import run

    client = make_client()
    scoring = None
    try:
        if args.league:
            league = client.league(args.league).data
            if not league:
                print(f"No Sleeper league with id {args.league}.", file=sys.stderr)
                return 1
            scoring = league.get("scoring_settings")
            args.sport = league.get("sport") or args.sport
        if args.availability:
            seasons = args.season or list(range(2019, int(client.state().data["season"])))
            print(render_availability(availability(client, seasons, scoring)))
            return 0
        seasons = args.season or [str(int(client.state(args.sport).data["season"]) - 1),
                                  str(client.state(args.sport).data["season"])]
        print(render_calibration(run(client, args.sport, seasons, scoring)))
    except FetchError as e:
        print(f"Can't reach Sleeper: {e}", file=sys.stderr)
        return 2
    return 0


def render_grades(rep) -> str:
    out = ["# Receipts: graded rulings\n"]
    if not rep.grades:
        return out[0] + "\nNo rulings frozen yet. Run `datadraft trade` first.\n"
    acc = (f"{rep.correct} of {rep.graded} right ({rep.accuracy:.0%})" if rep.graded
           else "no ACCEPT/REJECT/COUNTER ruling has 4 finished weeks yet")
    out.append(f"Accuracy: {acc}. Toss-ups are listed but not graded.\n")
    out += ["| Ruling | Trade | Weeks | Projected | Actual | Result |",
            "|---|---|---:|---:|---:|---|"]
    for g in rep.grades:
        trade = f"{', '.join(g.give)} for {', '.join(g.get)}" if g.give else g.key
        if g.status in ("graded", "pending") and g.weeks:
            nums = f"{_signed(g.projected)} | {_signed(g.realized)}"
        else:
            nums = "– | –"
        result = {True: "right", False: "wrong"}.get(g.correct, g.status)
        if g.note:
            result += f" ({g.note})"
        out.append(f"| {g.verdict} | {trade} | {len(g.weeks)} | {nums} | {result} |")
    out.append("\nProjected and actual are your lineup change in pts/week over the finished "
               "weeks, using hindsight-best lineups on both rosters.\n")
    out.append("## Band calibration\n")
    if len(rep.by_sport) > 1:
        out.append(f"Current band ±{rep.band:.1f} pts/week. {rep.calibration_note}:\n")
        for sport, (suggested, _, _, note) in sorted(rep.by_sport.items()):
            out.append(f"- {sport.upper()}: " + (
                f"not enough data ({note})" if suggested is None else
                f"the data suggests ±{suggested:.1f} ({note})"))
    elif rep.suggested_band is None:
        out.append(f"Current band ±{rep.band:.1f} pts/week. Not enough data: "
                   f"{rep.calibration_note}.")
    else:
        out.append(f"Current band ±{rep.band:.1f} pts/week; the data suggests "
                   f"±{rep.suggested_band:.1f} ({rep.calibration_note}). Rule with "
                   f"`--band {rep.suggested_band:.1f}` to try it.")
    return "\n".join(out) + "\n"


def cmd_grade(args) -> int:
    client = make_client()
    try:
        rep = grade_ledger(client, args.league)
    except FetchError as e:
        print(f"Can't reach Sleeper right now: {e}. Try again shortly.", file=sys.stderr)
        return 2
    print(render_grades(rep))
    return 0


def cmd_discord(args) -> int:
    from . import bot

    app_id, token = os.environ.get("DISCORD_APP_ID"), os.environ.get("DISCORD_BOT_TOKEN")
    if not (app_id and token):
        print("Set DISCORD_APP_ID and DISCORD_BOT_TOKEN (from discord.com/developers).",
              file=sys.stderr)
        return 1
    n = bot.register(app_id, token, args.guild)
    where = f"guild {args.guild}" if args.guild else "every server (global commands can "\
        "take up to an hour to appear)"
    print(f"Registered {n} slash commands for {where}.")
    print("Now set the application's Interactions Endpoint URL to "
          "https://<your host>/api/discord/interactions, and start the API with "
          "DISCORD_PUBLIC_KEY, DISCORD_LEAGUE and DATADRAFT_PUBLIC_URL.")
    return 0


def cmd_serve(args) -> int:
    from .api import serve

    serve(args.host, args.port)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="datadraft", description="NFL fantasy trade rulings "
                                "for Sleeper leagues.")
    sub = p.add_subparsers(dest="cmd", required=True)
    lg = sub.add_parser("leagues", help="list a Sleeper user's leagues and their ids")
    lg.add_argument("username")
    lg.add_argument("--season")
    lg.set_defaults(func=cmd_leagues)
    tr = sub.add_parser("trade", help="rule on a trade: 'A, B for C' (you send A, B)")
    tr.add_argument("league_id")
    tr.add_argument("trade")
    tr.add_argument("--no-court", action="store_true", help="skip the Claude arguments")
    tr.add_argument("--band", type=float, default=BAND, help="verdict band, pts/week")
    tr.set_defaults(func=cmd_trade)
    for name, fn, text in (("waivers", cmd_waivers, "best free-agent adds and who to drop"),
                           ("startsit", cmd_startsit, "this week's best lineup"),
                           ("find", cmd_find, "trade ideas that help both lineups")):
        sp = sub.add_parser(name, help=text)
        sp.add_argument("league_id")
        sp.add_argument("--team", required=True, help="Sleeper username or roster number")
        sp.set_defaults(func=fn)
    dbp = sub.add_parser("db", help="Postgres setup")
    dbp.add_argument("action", choices=["init"])
    dbp.set_defaults(func=cmd_db)
    pl = sub.add_parser("pipeline", help="run the daily build into Postgres")
    pl.add_argument("--league", action="append", help="league id (repeatable)")
    pl.set_defaults(func=cmd_pipeline)
    st = sub.add_parser("status", help="show the current daily build")
    st.set_defaults(func=cmd_status)
    cp = sub.add_parser("compare", help="backtest Sleeper projections vs the baseline")
    cp.add_argument("league_id")
    cp.add_argument("--weeks", default="6-8", help="finished weeks, e.g. 6-8")
    cp.set_defaults(func=cmd_compare)
    ca = sub.add_parser("calibrate", help="measure the playoff-odds priors from past seasons")
    ca.add_argument("--sport", choices=["nfl", "nba"], default="nfl")
    ca.add_argument("--season", action="append",
                    help="season (repeatable; default: last season and this one)")
    ca.add_argument("--availability", action="store_true",
                    help="NFL Questionable/Doubtful multipliers from nflverse injury reports "
                         "(default seasons 2019 to last season)")
    ca.add_argument("--league", help="score with this league's settings (default half-PPR "
                                     "for NFL, Sleeper's default points for NBA)")
    ca.set_defaults(func=cmd_calibrate)
    od = sub.add_parser("odds", help="playoff odds, or how a trade changes them")
    od.add_argument("league_id")
    od.add_argument("--trade", help="'A, B for C': odds without and with this trade")
    od.set_defaults(func=cmd_odds)
    gr = sub.add_parser("grade", help="grade frozen rulings against actual results")
    gr.add_argument("--league", help="only this league id")
    gr.set_defaults(func=cmd_grade)
    dc = sub.add_parser("discord", help="Discord bot setup")
    dc.add_argument("action", choices=["register"])
    dc.add_argument("--guild", help="register for one server only (instant)")
    dc.set_defaults(func=cmd_discord)
    sv = sub.add_parser("serve", help="run the HTTP API")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sv.set_defaults(func=cmd_serve)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
