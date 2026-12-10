"""Discord bot (phase 2): slash commands answered over Discord's HTTP interactions
endpoint, so there is no gateway connection or extra process to run.

The API hosts POST /api/discord/interactions. Discord signs every request (Ed25519);
anything unsigned is refused. Slow work is deferred: the API answers "thinking..."
within Discord's 3 s limit, then edits the reply when the engine is done.

This module only verifies signatures, defines the commands and turns the API's JSON
bodies into Discord messages. It never imports the engine's internals (D7), and every
message disables mentions, because names come from Sleeper as typed by leaguemates (D8).

Setup:
  1. Create an application at discord.com/developers; copy the application id, the
     public key and a bot token.
  2. DISCORD_APP_ID=... DISCORD_BOT_TOKEN=... datadraft discord register [--guild ID]
  3. Start the API with DISCORD_PUBLIC_KEY, DISCORD_LEAGUE (the Sleeper league id) and
     DATADRAFT_PUBLIC_URL, and set https://<host>/api/discord/interactions as the
     application's Interactions Endpoint URL.
"""

from __future__ import annotations

import os

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

API = "https://discord.com/api/v10"
PING, COMMAND = 1, 2
PONG, DEFERRED = 1, 5
NO_MENTIONS = {"parse": []}
COLORS = {"ACCEPT": 0x1E6B47, "COUNTER": 0x1F4E8C, "TOSS-UP": 0x5B6270, "REJECT": 0x8F1D22,
          "INVALID": 0x0E1726, "UNSUPPORTED": 0x5C5A52}
ICONS = {"ACCEPT": "✓", "COUNTER": "⇄", "TOSS-UP": "≈", "REJECT": "✕", "INVALID": "!",
         "UNSUPPORTED": "∅"}
GOLD = 0xC9A24A

COMMANDS = [
    {"name": "trade", "description": "Rule on a trade: you send A and B, you get C",
     "options": [{"type": 3, "name": "trade", "required": True,
                  "description": "e.g. Nico Collins, Tee Higgins for Bijan Robinson"}]},
    {"name": "odds", "description": "Playoff odds for every team"},
    {"name": "ideas", "description": "Trades that would help both lineups",
     "options": [{"type": 3, "name": "team", "required": True,
                  "description": "Team name, Sleeper display name or roster number"}]},
    {"name": "receipts", "description": "How past rulings graded against what happened"},
]


# ---- signatures ---------------------------------------------------------------------

def verify(public_key_hex: str, signature_hex: str, timestamp: str, body: bytes) -> bool:
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        key.verify(bytes.fromhex(signature_hex), timestamp.encode() + body)
        return True
    except (InvalidSignature, ValueError):
        return False


def option(interaction: dict, name: str) -> str:
    for o in (interaction.get("data") or {}).get("options") or []:
        if o.get("name") == name:
            return str(o.get("value", ""))
    return ""


# ---- messages -----------------------------------------------------------------------

def _clean(text) -> str:
    """Sleeper names are leaguemate-written: keep them from forming Markdown."""
    s = str(text)
    for ch in "\\*_~`|>[]":
        s = s.replace(ch, "\\" + ch)
    return s


def _names(players: list) -> str:
    return ", ".join(_clean(p["name"]) for p in players)


def _signed(x: float, unit: str = " pts/wk") -> str:
    v = round(x, 1)
    return (f"+{v:.1f}" if v > 0 else f"−{abs(v):.1f}" if v < 0 else "0.0") + unit


def _pct(p: float) -> str:
    if p <= 0:
        return "0%"
    if p >= 1:
        return "100%"
    if p < 0.005:
        return "<1%"
    if p > 0.995:
        return ">99%"
    return f"{round(p * 100)}%"


def message(content: str = "", embeds: list | None = None) -> dict:
    return {"content": content, "embeds": embeds or [], "allowed_mentions": NO_MENTIONS}


def error(text: str) -> dict:
    return message(f"⚠️ {_clean(text)}")


def _preview(body: dict) -> list:
    return [{"name": "Preview", "value": _clean(body["preview"])}] if body.get("preview") else []


def ruling(body: dict, url: str | None) -> dict:
    v = body["verdict"]
    t = body.get("trade")
    embed = {"title": f"{ICONS.get(v, '')} {v}", "color": COLORS.get(v, GOLD),
             "fields": _preview(body)}
    if t:
        embed["description"] = (f"**{_clean(t['me']['team'])}** sends {_names(t['give'])} to "
                                f"**{_clean(t['them']['team'])}** for {_names(t['get'])}.")
        embed["fields"] += [
            {"name": f"{_clean(t['me']['team'])} lineup", "value": _signed(t["me"]["delta"]),
             "inline": True},
            {"name": f"{_clean(t['them']['team'])} lineup",
             "value": _signed(t["them"]["delta"]), "inline": True},
            {"name": "Weeks", "value": f"{t['weeks'][0]}–{t['weeks'][-1]}", "inline": True}]
    else:
        embed["description"] = _clean(body.get("reason") or "No ruling.")
    c = body.get("counter")
    if v == "COUNTER" and c:
        embed["fields"].append({"name": "Counteroffer", "value": (
            f"Send {_names(c['give'])} for {_names(c['get'])}: "
            f"{_signed(c['me']['delta'])} for you, {_signed(c['them']['delta'])} for them")})
    if body.get("caveat") and body["caveat"] != body.get("preview"):
        embed["fields"].append({"name": "Caveat", "value": _clean(body["caveat"])})
    if url:
        embed["url"] = url
        embed["fields"].append({"name": "Full ruling", "value": f"[Arguments and card]({url})"})
    embed["footer"] = {"text": f"Projections as of {body['as_of']['build']} · "
                               f"{body.get('attribution', '')}"}
    return message(embeds=[embed])


def odds(body: dict, top: int = 12) -> dict:
    if body.get("error"):
        return error(body["error"])
    k = body["playoff_teams"]
    lines = []
    for i, t in enumerate(body["teams"][:top]):
        lines.append(f"`{_pct(t['playoff']):>4}` {_clean(t['team'])} · {t['wins']:g} W, "
                     f"{t['mean_wins']:.1f} projected")
        if i == k - 1:
            lines.append("── playoff line ──")
    w = body["weeks"]
    return message(embeds=[{
        "title": "Playoff odds", "color": GOLD, "description": "\n".join(lines),
        "fields": _preview(body),
        "footer": {"text": f"{body['sims']:,} simulated seasons, weeks {w[0]}–{w[-1]} · "
                           f"top {k} make it"}}])


def ideas(body: dict, team: str) -> dict:
    if body.get("error"):
        return error(body["error"])
    if not body["ideas"]:
        return message(f"No trade found that helps both {_clean(team)} and a leaguemate "
                       "right now.")
    fields = [{"name": f"{i + 1}. Get {_names(x['get'])} from {_clean(x['them']['team'])}",
               "value": f"Send {_names(x['give'])} · {_signed(x['me']['delta'])} for you, "
                        f"{_signed(x['them']['delta'])} for them"}
              for i, x in enumerate(body["ideas"])]
    needs = ", ".join(body["needs"]) or "none"
    return message(embeds=[{"title": f"Trade ideas for {_clean(team)}", "color": GOLD,
                            "description": f"Weak spots: {needs}. Run `/trade` on one for "
                                           "the full ruling.", "fields": _preview(body) + fields}])


def receipts(body: dict, top: int = 5) -> dict:
    acc = (f"{body['correct']} of {body['graded']} right ({_pct(body['accuracy'])})"
           if body["graded"] else "nothing graded yet")
    lines = []
    for g in body["grades"][:top]:
        mark = {True: "✓ right", False: "✕ wrong"}.get(g["correct"], g["status"])
        lines.append(f"**{g['verdict']}** {', '.join(map(_clean, g['give']))} for "
                     f"{', '.join(map(_clean, g['get']))} · {mark}")
    return message(embeds=[{"title": "Receipts", "color": GOLD,
                            "description": f"Accuracy: {acc}.\n\n" + ("\n".join(lines) or
                                                                       "No rulings saved yet.")}])


# ---- Discord HTTP ---------------------------------------------------------------------

def edit_original(app_id: str, token: str, payload: dict, *, client=None) -> None:
    """Replace the deferred 'thinking...' reply with the result."""
    http = client or httpx
    http.patch(f"{API}/webhooks/{app_id}/{token}/messages/@original", json=payload,
               timeout=10)


def register(app_id: str, bot_token: str, guild_id: str | None = None, *, client=None) -> int:
    """Install the slash commands (instantly for one guild, else globally)."""
    http = client or httpx
    path = f"/applications/{app_id}" + (f"/guilds/{guild_id}" if guild_id else "") + "/commands"
    res = http.put(API + path, json=COMMANDS, headers={"Authorization": f"Bot {bot_token}"},
                   timeout=10)
    res.raise_for_status()
    return len(res.json())


def settings_from_env() -> dict:
    return {"public_key": os.environ.get("DISCORD_PUBLIC_KEY", ""),
            "league": os.environ.get("DISCORD_LEAGUE", ""),
            "public_url": os.environ.get("DATADRAFT_PUBLIC_URL", "").rstrip("/")}
