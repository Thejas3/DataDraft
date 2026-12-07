"""Court eval (D12): 12 frozen evidence bundles through the real court call.

Pass bars, from the design doc:
  - 0 uncited sentences: no argument withheld by the validator after the last retry
  - 0 invented numbers: every number in rendered prose comes from evidence it cites
  - <= 1 regeneration per case on average

Usage:
  python evals/court/run.py --dry-run         # $0: a scripted client, checks the plumbing
  python evals/court/run.py --budget 1.00     # real calls (needs ANTHROPIC_API_KEY)

Run it whenever src/datadraft/prompts/ or the court call changes. CI does this on
those paths when the ANTHROPIC_API_KEY secret is set.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

from datadraft import court

HERE = Path(__file__).parent
CASES = HERE / "cases.json"
RESULTS = HERE / "results"
NUMBER = re.compile(r"[+−-]?\d+(?:\.\d+)?")
RANK = re.compile(r"\b(?:QB|RB|WR|TE|K|DEF|FLEX)\d{1,2}\b|\b\d-for-\d\b")
SWEEPING = re.compile(r"\b(every|each|all) (week|weeks)\b|\bnever\b|\balways\b", re.I)
SWEEP_EVIDENCE = "weeks where your lineup shows a"
VERDICT_WORDS = {"ACCEPT": "accept", "REJECT": "reject", "TOSS-UP": "toss-up",
                 "COUNTER": "counter"}


def load_cases() -> list[dict]:
    return json.loads(CASES.read_text())


# ---- checks -----------------------------------------------------------------------

def invented_numbers(text: str, cited: list, items: list[dict]) -> list[str]:
    """Numbers in the rendered sentence that no cited evidence value contains."""
    values = " ".join(str(i["value"]) for i in items if i["id"] in cited)
    allowed = set(NUMBER.findall(values.replace("−", "-")))
    allowed |= {n.lstrip("+-") for n in allowed}
    found = NUMBER.findall(RANK.sub("", text).replace("−", "-"))
    return [n for n in found if n not in allowed and n.lstrip("+-") not in allowed]


def check(case: dict, res: court.CourtResult) -> dict:
    items = case["items"]
    labels = {i["id"]: i["label"] for i in items}
    failures, warnings = [], []
    if res.notice and res.notice != court.WITHHELD:
        failures.append(f"no arguments: {res.notice}")
    if res.errors:
        failures.append(f"uncited/withheld after {res.calls} calls: {res.errors}")
    args = res.arguments
    for section in ("for", "against", "rationale"):
        for a in args.get(section, []):
            bad = invented_numbers(a.text, a.evidence_ids, items)
            if bad:
                failures.append(f"{section}: invented number(s) {bad} in {a.text!r}")
            if SWEEPING.search(a.text) and not any(
                    labels.get(e, "").startswith(SWEEP_EVIDENCE) for e in a.evidence_ids):
                warnings.append(f"{section}: sweeping claim without the weeks evidence: "
                                f"{a.text!r}")
    n_for, n_against = len(args.get("for", [])), len(args.get("against", []))
    n_why = len(args.get("rationale", []))
    if not res.errors and not (2 <= n_for <= 4 and 2 <= n_against <= 4 and 1 <= n_why <= 3):
        warnings.append(f"shape: {n_for} for / {n_against} against / {n_why} rationale")
    why = " ".join(a.text.lower() for a in args.get("rationale", []))
    others = [w for v, w in VERDICT_WORDS.items() if v != case["verdict"]]
    if any(re.search(rf"\b(?:should|would|verdict is|ruling is) {w}\b", why) for w in others):
        warnings.append(f"rationale may contradict the {case['verdict']} verdict: {why!r}")
    return {"id": case["id"], "verdict": case["verdict"], "calls": res.calls,
            "cost_usd": round(res.cost_usd, 4), "failures": failures, "warnings": warnings,
            "arguments": {s: [a.text for a in v] for s, v in args.items()}}


# ---- a $0 client for --dry-run ----------------------------------------------------

class ScriptedClient:
    """Answers with valid, cited arguments built from the bundle; the first call of
    every third case breaks a rule so the regeneration path is exercised too."""

    def __init__(self):
        self.beta = self.messages = self
        self.case = 0

    def create(self, **kw):
        prompt = kw["messages"][0]["content"]
        ids = re.findall(r'"id": "(E\d+)"', prompt)
        first = len(kw["messages"]) == 1
        if first:
            self.case += 1
        lead = "It adds 6 points." if first and self.case % 3 == 0 else \
            f"Your lineup changes by {{{ids[1]}}} a week."
        body = {"for": [{"text": lead, "evidence_ids": [ids[1]]},
                        {"text": f"The horizon starts at {{{ids[4]}}}.", "evidence_ids": [ids[4]]}],
                "against": [{"text": f"They change by {{{ids[2]}}}.", "evidence_ids": [ids[2]]},
                            {"text": f"It counts {{{ids[6]}}} weeks.", "evidence_ids": [ids[6]]}],
                "rationale": [{"text": f"The band is {{{ids[3]}}}.", "evidence_ids": [ids[3]]}]}
        return SimpleNamespace(stop_reason="end_turn", model=court.MODEL,
                               usage=SimpleNamespace(input_tokens=0, output_tokens=0),
                               content=[SimpleNamespace(type="text", text=json.dumps(body))])


# ---- runner -----------------------------------------------------------------------

def run(cases: list[dict], client=None, budget_usd: float = 1.0) -> dict:
    rows, spent = [], 0.0
    for case in cases:
        left = budget_usd - spent
        res = court.argue_bundle(case["prompt"], case["items"], client=client,
                                 budget_usd=left)
        spent += res.cost_usd
        rows.append(check(case, res))
        if res.notice == court.CAP_NOTICE:
            rows[-1]["failures"] = [f"skipped: eval budget ${budget_usd:.2f} reached"]
    regen = sum(max(r["calls"] - 1, 0) for r in rows) / max(len(rows), 1)
    summary = {
        "model": court.MODEL, "cases": len(rows),
        "passed": sum(not r["failures"] for r in rows),
        "uncited": sum(any("uncited" in f for f in r["failures"]) for r in rows),
        "invented": sum(any("invented" in f for f in r["failures"]) for r in rows),
        "mean_regenerations": round(regen, 2), "cost_usd": round(spent, 4),
        "warnings": sum(len(r["warnings"]) for r in rows),
    }
    summary["pass"] = (summary["passed"] == len(rows) and regen <= 1.0)
    return {"summary": summary, "cases": rows}


def report(out: dict) -> str:
    lines = [f"{'case':<26} {'verdict':<8} calls  cost     result"]
    for r in out["cases"]:
        status = "PASS" if not r["failures"] else "FAIL"
        lines.append(f"{r['id']:<26} {r['verdict']:<8} {r['calls']:>5}  "
                     f"${r['cost_usd']:<7.4f} {status}")
        lines += [f"    ! {f}" for f in r["failures"]]
        lines += [f"    ~ {w}" for w in r["warnings"]]
    s = out["summary"]
    lines.append("")
    lines.append(f"{s['passed']}/{s['cases']} cases pass · uncited {s['uncited']} · invented "
                 f"{s['invented']} · regenerations/case {s['mean_regenerations']} (bar <= 1) · "
                 f"warnings {s['warnings']} · ${s['cost_usd']:.4f} on {s['model']}")
    lines.append("EVAL PASS" if s["pass"] else "EVAL FAIL")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="scripted client, no API spend")
    ap.add_argument("--budget", type=float, default=1.00, help="max USD for the run")
    ap.add_argument("--case", action="append", help="run only these case ids")
    ap.add_argument("--save", action="store_true", help="write results/<timestamp>.json")
    a = ap.parse_args(argv)
    cases = [c for c in load_cases() if not a.case or c["id"] in a.case]
    out = run(cases, client=ScriptedClient() if a.dry_run else None, budget_usd=a.budget)
    print(report(out))
    if a.save and not a.dry_run:
        RESULTS.mkdir(exist_ok=True)
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%MZ")
        (RESULTS / f"{stamp}.json").write_text(json.dumps(out, indent=1))
    return 0 if out["summary"]["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
