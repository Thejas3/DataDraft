"""Rebuild cases.json: run each SPEC trade through the real engine on the recorded
league (treated as redraft) and freeze the evidence bundle and prompt the court sees.

Cases are frozen on purpose: the eval measures prompt changes, so its inputs must not
move when projections or engine code do. Rerun this only to refresh the cases.

  python evals/court/build_cases.py
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "tests"))

from conftest import from_recorded, replace  # noqa: E402
from datadraft import court  # noqa: E402
from datadraft.delta import resolve  # noqa: E402
from datadraft.engine import evaluate  # noqa: E402

HERE = Path(__file__).parent

# id, what the case stresses, you send, you receive, and optional tweaks:
#   injure: {name: status} set before projecting; notes: extra caveats on the ruling;
#   expect: the verdict the engine must still give, so a drifted case fails loudly.
SPECS: list[dict] = [
    # wins
    {"id": "accept-clean-1for1", "about": "clean 1-for-1 win", "expect": "ACCEPT",
     "give": ["Tyler Higbee"], "get": ["Bucky Irving"]},
    {"id": "accept-qb-for-wr", "about": "clean win, QB for WR", "expect": "ACCEPT",
     "give": ["Dak Prescott"], "get": ["Tetairoa McMillan"]},
    {"id": "accept-2for1-depth", "about": "2-for-1 win with the depth caveat",
     "expect": "ACCEPT", "give": ["Drew Allar", "KeAndre Lambert-Smith"],
     "get": ["C.J. Stroud"]},
    # losses
    {"id": "reject-lopsided", "about": "lopsided loss", "expect": "REJECT",
     "give": ["Nico Collins"], "get": ["Joe Flacco"]},
    {"id": "reject-narrow", "about": "narrow loss just outside the band", "expect": "REJECT",
     "give": ["Kendrick Bourne"], "get": ["Ted Hurst III"]},
    {"id": "reject-2for1-both-lose", "about": "2-for-1 where both teams lose, forced drop",
     "expect": "REJECT", "give": ["Dallas Goedert", "Jayden Reed"], "get": ["Jordan Love"]},
    # toss-ups
    {"id": "tossup-no-change", "about": "nothing changes for either lineup",
     "expect": "TOSS-UP", "give": ["Gunnar Helm"], "get": ["Malik Benson"]},
    {"id": "tossup-forced-drop", "about": "toss-up with a forced drop", "expect": "TOSS-UP",
     "give": ["J.J. McCarthy"], "get": ["Samaje Perine"]},
    # counteroffers
    {"id": "counter-2for1", "about": "COUNTER on a losing 2-for-1", "expect": "COUNTER",
     "give": ["Emanuel Wilson", "Mike Evans"], "get": ["DJ Moore"]},
    {"id": "counter-2for2", "about": "COUNTER on an even 2-for-2", "expect": "COUNTER",
     "give": ["Jalen McMillan", "Evan Engram"], "get": ["Oronde Gadsden", "David Njoku"]},
    # injuries and caveats
    {"id": "injury-both-sides", "about": "injured players on both sides",
     "give": ["Zach Charbonnet"], "get": ["Chase Brown"],
     "injure": {"Zach Charbonnet": "Questionable", "Chase Brown": "Doubtful"}},
    {"id": "caveat-1for2", "about": "1-for-2 win carrying the depth caveat",
     "expect": "ACCEPT", "give": ["Xavier Worthy"], "get": ["Omar Cooper Jr.", "Jalen Coker"]},
]


def build(spec: dict, raw: dict) -> dict:
    snap = from_recorded(raw, league_type=0)
    if spec.get("injure"):
        players = copy.deepcopy(snap.players)
        for name, status in spec["injure"].items():
            players[resolve(snap, name)]["injury_status"] = status
        snap = replace(snap, players=players)
    give = [resolve(snap, n) for n in spec["give"]]
    get = [resolve(snap, n) for n in spec["get"]]
    res = evaluate({"type": "trade", "give": give, "get": get}, snap.snapshot_id,
                   snapshot=snap, use_court=False, freeze=False)
    r = res.ruling
    assert r.delta is not None, f"{spec['id']}: {r.verdict} {r.reason}"
    if spec.get("expect"):
        assert r.verdict == spec["expect"], f"{spec['id']}: got {r.verdict}"
    r.notes.extend(spec.get("notes", []))
    items = court.bundle(snap, res.matrix, r)
    return {"id": spec["id"], "about": spec["about"], "verdict": r.verdict,
            "prompt": court._prompt(snap, r, items), "items": items}


def main() -> None:
    raw = json.loads((ROOT / "tests" / "fixtures" / "league_2026_w8.json").read_text())
    cases = [build(s, raw) for s in SPECS]
    (HERE / "cases.json").write_text(json.dumps(cases, indent=1, ensure_ascii=False) + "\n")
    for c in cases:
        print(f"{c['id']:<26} {c['verdict']:<8} {len(c['items']):>2} items  {c['about']}")


if __name__ == "__main__":
    main()
