"""Bounded trade finder (§8, phase 2 per D2).

One side of every candidate is the user's team. Candidates are 1-for-1 and 2-for-1
swaps (either direction) with each other roster, pruned to trades that bring the user
a player at one of their positions of need and send the counterparty a player at one
of theirs. A points heuristic keeps the top POOL, and each of those goes through the
same canonical delta (§3: horizon, forced drops) a ruling uses. Kept: d_me > 0 and
d_them > 0. Ranked by d_me, then d_them; the top SHOW each bring in different players.

Weak position: a slot type (QB/RB/WR/TE/FLEX/...) where one of the team's starters,
ranked within that slot type, projects for fewer ROS points than the league median
starter of the same rank. ROS points here are a pruning heuristic only, never a
player value; every kept trade is judged on the lineup delta alone.
"""

from __future__ import annotations

import itertools
import statistics
from dataclasses import dataclass

from .delta import Evaluator, Invalid, Trade, TradeDelta, active, horizon
from .lineup import SLOT_ELIGIBILITY
from .projections import cell, positions

POOL = 200
NON_NESTED_POOL = 100  # assignment-solver layouts narrow the scan (§8)
SHOW = 3
PER_PLAYER = 30
NESTED = {"QB", "RB", "WR", "TE", "K", "DEF", "FLEX", "SUPER_FLEX"}


@dataclass
class Find:
    delta: TradeDelta
    fills: list  # my positions of need this trade fills

    @property
    def trade(self) -> Trade:
        return self.delta.trade


@dataclass
class Finds:
    roster_id: int
    picks: list  # Find, best first
    needs: list  # my weak slot types
    considered: int  # candidates that passed pruning
    scanned: int  # candidates that got the full delta
    weeks: tuple


def starters_by_slot(ev: Evaluator, players: frozenset, ros: dict) -> dict:
    """{slot type: [ROS points of the starters there, best first]} from the first
    horizon week's optimal lineup."""
    _, lineup = ev.week(players, ev.weeks[0])
    out: dict = {}
    for pid, slot in lineup.items():
        out.setdefault(slot, []).append(ros.get(pid, 0.0))
    return {s: sorted(v, reverse=True) for s, v in out.items()}


def weak_positions(by_team: dict) -> dict:
    """{roster_id: set of weak slot types}: below the league median at any rank. A slot
    other teams fill and this one leaves empty counts as zero."""
    medians: dict = {}
    for slots in by_team.values():
        for s, pts in slots.items():
            for i, p in enumerate(pts):
                medians.setdefault((s, i), []).append(p)
    medians = {k: statistics.median(v) for k, v in medians.items()}
    def at(slots, s, i):
        pts = slots.get(s, [])
        return pts[i] if i < len(pts) else 0.0

    return {rid: {s for (s, i), med in medians.items() if at(slots, s, i) < med}
            for rid, slots in by_team.items()}


def _fits(snap, pid: str, slot: str) -> bool:
    return bool(positions(snap.players, pid) & SLOT_ELIGIBILITY.get(slot, set()))


def _lift(snap, incoming, needs, rid, ros, worst) -> float:
    """ROS points the incoming players add over the team's weakest starter at a need."""
    return sum(max([ros[p] - worst(rid, s) for s in needs if _fits(snap, p, s)] or [0.0])
               for p in incoming)


def _marginal_candidates(snap, base: Evaluator, rosters: dict, rid: int) -> dict:
    """NBA: every position fills UTIL and lineups are daily, so slot medians say little.
    Rank by marginal lineup value instead: what each incoming player adds to the
    receiving roster minus what each outgoing one costs it, ignoring interactions.
    The full evaluation (forced drops included) decides."""
    total = {r: base.total(ps) for r, ps in rosters.items()}

    def out(r, p):
        return total[r] - base.total(rosters[r] - {p})

    def into(r, p):
        return base.total(rosters[r] | {p}) - total[r]

    mine = rosters[rid]
    my_out = {y: out(rid, y) for y in mine}
    cands = {}
    for them, theirs in rosters.items():
        if them == rid:
            continue
        their_out = {x: out(them, x) for x in theirs}
        my_in = {x: into(rid, x) for x in theirs}
        their_in = {y: into(them, y) for y in mine}
        for y in mine:
            for x in theirs:
                h = min(my_in[x] - my_out[y], their_in[y] - their_out[x])
                if h > 0:
                    cands[(them, (y,), (x,))] = h
    return cands


def nba_needs(base: Evaluator, players: frozenset) -> list:
    """Slot types this roster leaves empty on two or more game days next week."""
    empty = base.empty_days(players, base.weeks[0])
    return sorted(s for s, n in empty.items() if n >= 2)


def find_trades(snap, matrix: dict, rid: int, *, top: int = SHOW,
                pool: int | None = None) -> Finds:
    full = horizon(snap, ())
    if not full:
        return Finds(rid, [], [], 0, 0, full)
    base = Evaluator(snap, matrix, full)
    rosters = {int(r["roster_id"]): active(snap, int(r["roster_id"])) for r in snap.rosters}
    if base.daily:
        cands = _marginal_candidates(snap, base, rosters, rid)
        return _evaluate(snap, matrix, rid, cands, nba_needs(base, rosters[rid]), full, base,
                         pool or NON_NESTED_POOL, top, set())
    everyone = {p for ps in rosters.values() for p in ps}
    ros = {p: sum(cell(matrix, w, p).points for w in full) for p in everyone}
    by_team = {r: starters_by_slot(base, ps, ros) for r, ps in rosters.items()}
    weak = weak_positions(by_team)
    needs = sorted(weak.get(rid, set()))
    mine = rosters[rid]

    def worst(r, slot):
        return min(by_team[r].get(slot) or [0.0])

    cands: dict = {}
    for them, theirs in rosters.items():
        if them == rid:
            continue
        # Their players who would beat my worst starter at one of my needs ...
        gets = [x for x in theirs if any(_fits(snap, x, s) and ros[x] > worst(rid, s)
                                         for s in weak.get(rid, ()))]
        # ... and my players who fit one of their needs.
        gives = [y for y in mine if any(_fits(snap, y, s) for s in weak.get(them, ()))]
        if not gets or not gives:
            continue
        shapes = [((y,), (x,)) for y in gives for x in gets]
        shapes += [(ys, (x,)) for ys in itertools.combinations(gives, 2) for x in gets]
        shapes += [((y,), xs) for y in gives for xs in itertools.combinations(gets, 2)]
        for give, get in shapes:
            # Heuristic only: how far each side's incoming players clear its weakest
            # starter at a need, and the smaller of the two, so mutual fits rank first.
            h = min(_lift(snap, get, weak[rid], rid, ros, worst),
                    _lift(snap, give, weak[them], them, ros, worst))
            if h > 0:
                cands[(them, tuple(sorted(give)), tuple(sorted(get)))] = h
    nested = all(s in NESTED for s in base.slots)
    return _evaluate(snap, matrix, rid, cands, needs, full, base,
                     pool or (POOL if nested else NON_NESTED_POOL), top, weak[rid])


def _evaluate(snap, matrix, rid, cands, needs, full, base, limit, top, weak_mine) -> Finds:
    considered = len(cands)
    shortlist, per_player = [], {}
    for key, _ in sorted(cands.items(), key=lambda kv: (-kv[1], kv[0])):
        # No single player may take more than PER_PLAYER slots, so one star can't
        # crowd every other idea out of the shortlist.
        if any(per_player.get(p, 0) >= PER_PLAYER for p in key[1] + key[2]):
            continue
        for p in key[1] + key[2]:
            per_player[p] = per_player.get(p, 0) + 1
        shortlist.append((key, cands[key]))
        if len(shortlist) >= limit:
            break

    evaluators: dict = {full: base}
    kept = []
    for (them, give, get), _ in shortlist:
        weeks = horizon(snap, give + get)
        if not weeks:
            continue
        ev = evaluators.setdefault(weeks, Evaluator(snap, matrix, weeks))
        try:
            d = ev.trade(Trade(rid, them, give, get))
        except Invalid:
            continue
        if d.me.delta > 0 and d.them.delta > 0:
            fills = sorted(s for s in (weak_mine or needs)
                           if any(_fits(snap, x, s) for x in get))
            kept.append(Find(d, fills))
    kept.sort(key=lambda f: (-f.delta.me.delta, -f.delta.them.delta,
                             f.trade.them, f.trade.give, f.trade.get))
    # Show different ideas: each pick must bring in players no better pick already did.
    picks, seen = [], set()
    for f in kept:
        if seen & set(f.trade.get):
            continue
        picks.append(f)
        seen |= set(f.trade.get)
        if len(picks) == top:
            break
    return Finds(rid, picks, needs, considered, len(shortlist), full)
