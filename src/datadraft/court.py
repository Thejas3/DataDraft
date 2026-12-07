"""The court (§6): an evidence bundle, one structured Claude call, and a citation
validator. The verdict and numbers are already decided; the court only argues them.

D8: the prompt names teams only as "your team" / "roster N" and players by canonical
name, so no leaguemate-written text reaches the model.
D21: the model writes every number as an {E#} placeholder, rendered from the bundle
afterwards. A bare digit in prose (outside WR2-style ranks) fails validation."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .delta import Side, TradeDelta, player_name
from .projections import cell

MODEL = os.environ.get("DATADRAFT_MODEL", "claude-opus-5-5")
MAX_CALLS = 3  # one call plus up to 2 regenerations
MAX_TOKENS = 4000
# $ per million tokens: (input, output, cache read). 5-minute cache writes cost 1.25x
# input. A refusal fallback is billed at the serving model's rates, so price by
# response.model; unknown models use the most expensive row, so the cap errs safe.
PRICES = {"claude-opus-5-5": (4.0, 20.0, 0.20), "claude-opus-5": (5.0, 25.0, 0.50),
          "claude-opus-4-8": (5.0, 25.0, 0.50), "claude-sonnet-5-5": (2.0, 10.0, 0.20),
          "claude-fable-5-1": (10.0, 50.0, 0.25)}
PRICE_UNKNOWN = (10.0, 50.0, 1.0)
CAP_NOTICE = "Arguments unavailable today (the daily spend cap was reached). " \
             "The ruling and numbers are unaffected."
PLACEHOLDER = re.compile(r"\{(E\d+)\}")
WHITELIST = re.compile(r"\b(?:QB|RB|WR|TE|K|DEF|FLEX)\d{1,2}\b|\b\d-for-\d\b")
WITHHELD = "Some arguments were withheld because they could not be sourced."

SCHEMA = {
    "type": "object",
    "properties": {
        k: {"type": "array", "items": {
            "type": "object",
            "properties": {"text": {"type": "string"},
                           "evidence_ids": {"type": "array", "items": {"type": "string"}}},
            "required": ["text", "evidence_ids"],
            "additionalProperties": False}}
        for k in ("for", "against", "rationale")
    },
    "required": ["for", "against", "rationale"],
    "additionalProperties": False,
}

# D12: prompt files live in prompts/; editing one triggers the court eval in CI.
PROMPTS = Path(__file__).parent / "prompts"
SYSTEM = (PROMPTS / "court_system.md").read_text().strip()


@dataclass
class Argument:
    text: str
    evidence_ids: list


@dataclass
class CourtResult:
    arguments: dict = field(default_factory=dict)  # section -> [Argument]
    notice: str = ""
    calls: int = 0
    cost_usd: float = 0.0
    errors: list = field(default_factory=list)  # validator errors left after the last call


def call_cost(resp) -> float:
    """Dollar cost of one response from its usage block."""
    usage = getattr(resp, "usage", None)
    if usage is None:
        return 0.0
    inp, out, read = PRICES.get(getattr(resp, "model", MODEL), PRICE_UNKNOWN)
    g = lambda k: float(getattr(usage, k, 0) or 0)  # noqa: E731
    return (g("input_tokens") * inp + g("output_tokens") * out
            + g("cache_read_input_tokens") * read
            + g("cache_creation_input_tokens") * inp * 1.25) / 1e6


def worst_case_cost(messages: list, system: str) -> float:
    """An upper bound before a call: ~3 characters per token in, max_tokens out."""
    inp, out, _ = PRICES.get(MODEL, PRICE_UNKNOWN)
    chars = len(system) + sum(len(str(m["content"])) for m in messages)
    return (chars / 3 * inp + MAX_TOKENS * out) / 1e6


# ---- evidence bundle ---------------------------------------------------------------

def _fmt(x: float) -> str:
    return f"{x:+.1f}" if isinstance(x, float) else str(x)


def bundle(snap, matrix, ruling) -> list[dict]:
    d: TradeDelta = ruling.delta
    items: list[dict] = []

    def add(label: str, value) -> str:
        eid = f"E{len(items) + 1}"
        items.append({"id": eid, "label": label, "value": value})
        return eid

    weeks = d.weeks
    add("verdict (fixed)", ruling.verdict)
    add("your lineup change, pts/week over the horizon", _fmt(d.me.delta))
    add("their lineup change, pts/week over the horizon", _fmt(d.them.delta))
    add("verdict band, pts/week", f"{ruling.band:.1f}")
    add("first week counted", f"week {weeks[0]}")
    add("last week counted (final playoff week)", f"week {weeks[-1]}")
    add("weeks counted", str(len(weeks)))
    for label, side_pids, side in (("you send", d.trade.give, d.me),
                                   ("you receive", d.trade.get, d.me)):
        for pid in side_pids:
            name = player_name(snap.players, pid)
            avg = sum(cell(matrix, w, pid).points for w in weeks) / len(weeks)
            add(f"{name} ({label}): projected pts/week", f"{avg:.1f}")
            slot = side.lineup_after.get(pid) if label == "you receive" else \
                side.lineup_before.get(pid)
            where = "your" if label == "you receive" else "your current"
            add(f"{name}: slot in {where} week-{weeks[0]} lineup", slot or "bench")
    for who, side in (("you", d.me), ("they", d.them)):
        for pid in side.forced_drops:
            add(f"forced drop ({who}, roster limit)", player_name(snap.players, pid))
    per_week = d.me.per_week
    best = max(per_week.items(), key=lambda kv: kv[1])
    worst = min(per_week.items(), key=lambda kv: kv[1])
    if best[1] > 0:  # a "best week" of zero or less is no argument for the trade
        add("your best week for this trade", f"week {best[0]}: {_fmt(best[1])} pts")
    if worst[1] < 0:
        add("your worst week for this trade", f"week {worst[0]}: {_fmt(worst[1])} pts")
    for label, n in (("gain", sum(v > 0 for v in per_week.values())),
                     ("loss", sum(v < 0 for v in per_week.values()))):
        add(f"weeks where your lineup shows a {label}", f"{n} of {len(weeks)}")
    if ruling.counter:
        c = ruling.counter
        add("counteroffer: you send", ", ".join(player_name(snap.players, p) for p in c.trade.give))
        add("counteroffer: you receive", ", ".join(player_name(snap.players, p) for p in c.trade.get))
        add("counteroffer: your change, pts/week", _fmt(c.me.delta))
        add("counteroffer: their change, pts/week", _fmt(c.them.delta))
    for n in ruling.notes:
        add("caveat", n)
    return items


# ---- validator ---------------------------------------------------------------------

def validate(raw: dict, ids: set) -> tuple[dict, list]:
    """Return (passing arguments by section, error strings for the failing ones)."""
    ok, errors = {}, []
    for section in ("for", "against", "rationale"):
        ok[section] = []
        for i, item in enumerate(raw.get(section) or []):
            text = str(item.get("text", "")).strip()
            cited = [str(e) for e in item.get("evidence_ids") or []]
            where = f"{section}[{i}]"
            used = PLACEHOLDER.findall(text)
            bad = sorted({e for e in cited + used if e not in ids})
            prose = WHITELIST.sub("", PLACEHOLDER.sub("", text))
            if not text:
                errors.append(f"{where}: empty sentence")
            elif not cited:
                errors.append(f"{where}: no evidence_ids")
            elif bad:
                errors.append(f"{where}: unknown evidence ids {', '.join(bad)}")
            elif re.search(r"\d", prose):
                errors.append(f"{where}: bare number in text; use {{E#}} placeholders")
            elif len(re.findall(r"[.!?](?:\s|$)", text)) > 1:
                errors.append(f"{where}: more than one sentence")
            else:
                ok[section].append(Argument(text, sorted(set(cited) | set(used))))
    return ok, errors


def render(text: str, items: list[dict]) -> str:
    values = {i["id"]: str(i["value"]) for i in items}
    return PLACEHOLDER.sub(lambda m: values[m.group(1)], text)


# ---- the call ----------------------------------------------------------------------

def _prompt(snap, ruling, items) -> str:
    d = ruling.delta
    sport = ("Sport: NBA (points league; lineups are set daily, so a player's weekly "
             "points depend on how many games he plays).\n") if snap.sport == "nba" else ""
    return (
        sport + f"Trade: your team sends {', '.join(player_name(snap.players, p) for p in d.trade.give)} "
        f"to roster {d.trade.them} for "
        f"{', '.join(player_name(snap.players, p) for p in d.trade.get)}.\n"
        f"Verdict: {ruling.verdict}.\n\nEvidence bundle:\n"
        + json.dumps(items, indent=1)
    )


def argue(snap, matrix, ruling, client=None, budget_usd: float | None = None) -> CourtResult:
    """budget_usd: what's left of today's LLM spend cap; a call starts only if its worst
    case fits, so the cap is never exceeded. None means no cap (the CLI)."""
    items = bundle(snap, matrix, ruling)
    return argue_bundle(_prompt(snap, ruling, items), items, client=client,
                        budget_usd=budget_usd)


def argue_bundle(prompt: str, items: list[dict], client=None,
                 budget_usd: float | None = None) -> CourtResult:
    """The call, validate and regenerate loop on a prepared prompt and evidence bundle.
    The court eval (evals/court) drives this directly with frozen bundles."""
    ids = {i["id"] for i in items}
    if client is None:
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            return CourtResult(notice="Court arguments skipped: set ANTHROPIC_API_KEY to "
                                      "enable them. The ruling and numbers are unaffected.")
        import anthropic
        client = anthropic.Anthropic()
    messages = [{"role": "user", "content": prompt}]
    result = CourtResult()
    passed: dict = {}
    for attempt in range(MAX_CALLS):
        if budget_usd is not None and \
                result.cost_usd + worst_case_cost(messages, SYSTEM) > budget_usd:
            result.notice = CAP_NOTICE if attempt == 0 else WITHHELD
            break
        result.calls += 1
        try:
            # Server-side refusal fallback: a declined request is re-run on a model
            # chosen by refusal category, inside the same call.
            resp = client.beta.messages.create(
                model=MODEL, max_tokens=MAX_TOKENS, system=SYSTEM, messages=messages,
                output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            )
        except Exception as e:  # network, auth, rate limit: the ruling still renders
            result.notice = f"Court arguments unavailable ({type(e).__name__}). " \
                            "The ruling and numbers are unaffected."
            break
        result.cost_usd += call_cost(resp)
        if resp.stop_reason == "refusal":
            result.notice = "Court arguments unavailable (the model declined)."
            break
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            raw, errors = {}, ["response was not valid JSON"]
            passed = {}
        else:
            passed, errors = validate(raw, ids)
        result.errors = errors
        if not errors:
            break
        if attempt < MAX_CALLS - 1:
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": "Fix these validation errors and "
                          "return the full JSON again:\n- " + "\n- ".join(errors)}]
        else:
            result.notice = WITHHELD
    for section, args in passed.items():
        result.arguments[section] = [Argument(render(a.text, items), a.evidence_ids)
                                     for a in args]
    return result
