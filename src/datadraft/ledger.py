"""Freeze each ruling with the per-week numbers it was made on (D18), plus the four
rosters (both sides, with and without the trade, forced drops applied) and the scoring
context, so grade.py can score it against actual results without the original build."""

from __future__ import annotations

import hashlib
import json
import time

from . import ENGINE_VERSION, db
from .delta import Side, TradeDelta, active
from .ingest import data_dir
from .lineup import starting_slots
from .projections import positions


def side_rosters(before: frozenset, out: tuple, came: tuple, drops: tuple) -> dict:
    """The side's active roster without and with the trade, forced drops applied."""
    after = (set(before) - set(out) | set(came)) - set(drops)
    return {"without": sorted(before), "with": sorted(after)}


def _side(s: Side, snap, out: tuple, came: tuple) -> dict:
    row = {"roster_id": s.roster_id, "before": s.before, "after": s.after,
           "per_week": s.per_week, "delta": s.delta, "forced_drops": list(s.forced_drops)}
    if snap is not None:
        row["rosters"] = side_rosters(active(snap, s.roster_id), out, came, s.forced_drops)
    return row


def _trade(d: TradeDelta, snap=None) -> dict:
    t = d.trade
    return {"give": list(t.give), "get": list(t.get), "weeks": list(d.weeks),
            "me": _side(d.me, snap, t.give, t.get), "them": _side(d.them, snap, t.get, t.give)}


def _context(snap, *trades: TradeDelta) -> dict:
    """What scoring a frozen roster needs: season, scoring, starting slots, positions."""
    return _context_for(snap, {rid for d in trades if d
                               for rid in (d.me.roster_id, d.them.roster_id)})


def _context_for(snap, roster_ids: set) -> dict:
    pids = {p for rid in roster_ids for p in active(snap, rid)}
    extra = {}
    if snap.sport == "nba":
        from . import nba

        extra["from_day"] = nba.clears(snap).isoformat()  # days before it aren't graded
    return {**extra, "season": snap.season, "sport": snap.sport, "scoring": snap.scoring,
            "slots": starting_slots(snap.roster_positions),
            "positions": {p: sorted(positions(snap.players, p)) for p in sorted(pids)},
            "names": {p: _name(snap, p) for p in sorted(pids)}}


def _name(snap, pid: str) -> str:
    p = snap.players.get(pid) or {}
    return p.get("full_name") or " ".join(x for x in (p.get("first_name"), p.get("last_name")) if x) or pid


def ruling_key(action: dict, snapshot_id: str) -> str:
    blob = json.dumps([action, snapshot_id, ENGINE_VERSION], sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def freeze(action: dict, snapshot_id: str, league_id: str, ruling, snap=None) -> str:
    """Append the ruling unless this exact (action, snapshot, engine) is already there."""
    key = ruling_key(action, snapshot_id)
    row = _row(key, action, snapshot_id, league_id, ruling, snap)
    if db.enabled():
        db.conn().execute("insert into ledger (key, frozen_at, snapshot_id, row) values "
                          "(%s, %s, %s, %s) on conflict do nothing",
                          (key, row["frozen_at"], snapshot_id, json.dumps(row)))
        return key
    path = data_dir() / "ledger.jsonl"
    if path.exists() and any(json.loads(l)["key"] == key for l in path.read_text().splitlines()):
        return key
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(row) + "\n")
    return key


def _row(key, action, snapshot_id, league_id, ruling, snap=None) -> dict:
    row = {
        "key": key, "frozen_at": time.time(), "engine_version": ENGINE_VERSION,
        "league_id": league_id, "snapshot_id": snapshot_id, "action": action,
        "verdict": ruling.verdict, "reason": ruling.reason, "band": ruling.band,
        "trade": _trade(ruling.delta, snap) if ruling.delta else None,
        "counter": _trade(ruling.counter, snap) if ruling.counter else None,
    }
    if snap is not None and ruling.delta:
        row["context"] = _context(snap, ruling.delta, ruling.counter)
    return row


def backfill(row: dict, snap) -> dict:
    """Add rosters and context to a row frozen before they were stored, from its own
    snapshot (snapshot payloads referenced by the ledger are kept, D20)."""
    if row.get("context") or not row.get("trade"):
        return row
    row = json.loads(json.dumps(row))
    for t in (row["trade"], row.get("counter")):
        if not t:
            continue
        for side, out, came in (("me", t["give"], t["get"]), ("them", t["get"], t["give"])):
            s = t[side]
            s["rosters"] = side_rosters(active(snap, s["roster_id"]), out, came,
                                        s["forced_drops"])
    row["context"] = _context_for(snap, {row["trade"]["me"]["roster_id"],
                                         row["trade"]["them"]["roster_id"]})
    return row


def rows(league_id: str | None = None) -> list[dict]:
    """Every frozen ruling, oldest first, optionally for one league."""
    if db.enabled():
        got = [r[0] for r in db.conn().execute("select row from ledger order by frozen_at")]
    else:
        path = data_dir() / "ledger.jsonl"
        got = [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []
    return [r for r in got if league_id is None or r.get("league_id") == league_id]
