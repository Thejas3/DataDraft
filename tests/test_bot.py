"""Discord bot: signed interactions only, deferred replies edited with the result,
Sleeper text escaped and mentions disabled (D8)."""

import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from datadraft import bot

KEY = Ed25519PrivateKey.generate()
PUBLIC = KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


class FakeHttp:
    def __init__(self):
        self.calls = []

    def patch(self, url, json=None, **kw):
        self.calls.append(("PATCH", url, json))

    def put(self, url, json=None, headers=None, **kw):
        self.calls.append(("PUT", url, json, headers))
        body = json

        class Res:
            def raise_for_status(self):
                pass

            def json(self):
                return body

        return Res()


def signed(payload: dict, ts="1700000000") -> tuple[bytes, dict]:
    raw = json.dumps(payload).encode()
    sig = KEY.sign(ts.encode() + raw).hex()
    return raw, {"X-Signature-Ed25519": sig, "X-Signature-Timestamp": ts,
                 "Content-Type": "application/json"}


def test_verify_accepts_only_discords_signature():
    raw, h = signed({"type": 1})
    assert bot.verify(PUBLIC, h["X-Signature-Ed25519"], h["X-Signature-Timestamp"], raw)
    assert not bot.verify(PUBLIC, h["X-Signature-Ed25519"], "1700000001", raw)
    assert not bot.verify(PUBLIC, "00" * 64, h["X-Signature-Timestamp"], raw)
    assert not bot.verify(PUBLIC, "not hex", "1", raw)


def test_messages_escape_sleeper_text_and_never_mention():
    body = {"verdict": "ACCEPT", "reason": "", "caveat": None, "counter": None,
            "as_of": {"build": "2026-11-03T08:00Z"}, "attribution": "Data: Sleeper",
            "trade": {"give": [{"name": "A*B"}], "get": [{"name": "@everyone"}],
                      "weeks": [9, 17],
                      "me": {"team": "**Bold**", "delta": 2.04},
                      "them": {"team": "x_y", "delta": -0.96}}}
    m = bot.ruling(body, "https://dd.example/c/abc")
    e = m["embeds"][0]
    assert m["allowed_mentions"] == {"parse": []}
    assert "\\*\\*Bold\\*\\*" in e["description"] and "A\\*B" in e["description"]
    assert e["fields"][0]["value"] == "+2.0 pts/wk" and e["fields"][1]["value"] == "−1.0 pts/wk"
    assert e["url"] == "https://dd.example/c/abc" and e["title"] == "✓ ACCEPT"


def test_register_puts_every_command():
    http = FakeHttp()
    assert bot.register("app1", "tok", "g1", client=http) == len(bot.COMMANDS)
    method, url, payload, headers = http.calls[0]
    assert method == "PUT" and url.endswith("/applications/app1/guilds/g1/commands")
    assert headers["Authorization"] == "Bot tok"
    assert {c["name"] for c in payload} == {"trade", "odds", "ideas", "receipts"}
