"""The HTTP API: passphrase gate, league allowlist, rate limit, spend cap, progressive
court load, public ruling page, and the waiver / start-sit / player routes."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from datadraft import db
from datadraft.api import Settings, caveats, create_app
from datadraft.pipeline import run_daily
from test_court import GOOD, FakeClient
from test_pipeline import DAY, TEST_URL, Clock, FakeSleeper, fake_history, fake_nflverse

PASS = "touchdown-tuesday"
TRADE_NAMES = ("Marvin Harrison Jr.", "Dalton Kincaid", "MarShawn Lloyd")


@pytest.fixture
def world(monkeypatch, recorded_raw):
    try:
        setup = db.connect(TEST_URL)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"no test Postgres at {TEST_URL}: {e}")
    schema = f"t_{uuid.uuid4().hex[:10]}"
    setup.execute(f"create schema {schema}")
    url = f"{TEST_URL}?options=-csearch_path%3D{schema}"
    monkeypatch.setenv("DATABASE_URL", url)  # every API thread connects into the schema
    c = db.connect(url)
    db.init(c)
    clock = Clock()
    run_daily(c, FakeSleeper(db.PgPayloadStore(c), recorded_raw, clock), ["fixture"],
              nflverse=fake_nflverse, history=fake_history, now=clock)
    yield {"raw": recorded_raw, "clock": clock, "conn": c}
    c.close()
    setup.execute(f"drop schema {schema} cascade")
    setup.close()


def app_client(world, **kw):
    def factory():
        return FakeSleeper(db.PgPayloadStore(db.conn()), world["raw"], world["clock"])

    court = kw.pop("court_client", None)
    http = kw.pop("http", None)
    settings = Settings(passphrase=PASS, secret="s3cret", leagues=["fixture"], **kw)
    app = create_app(settings, client_factory=factory, court_client=court, now=world["clock"],
                     discord_http=http)
    return TestClient(app)


def logged_in(world, **kw):
    t = app_client(world, **kw)
    assert t.post("/api/session", json={"passphrase": PASS}).status_code == 204
    return t


def pid(raw, name):
    return next(p for p, v in raw["players"].items() if v.get("full_name") == name)


def trade_body(raw):
    a, b, c = (pid(raw, n) for n in TRADE_NAMES)
    return {"give": [a, b], "get": [c]}


def test_passphrase_gate(world):
    t = app_client(world)
    assert t.get("/api/session").status_code == 401
    bad = t.post("/api/session", json={"passphrase": "nope"})
    assert bad.status_code == 401 and bad.json()["detail"] == "That's not it."
    assert t.post("/api/session", json={"passphrase": PASS}).status_code == 204
    assert t.get("/api/session").json()["leagues"] == ["fixture"]
    t.cookies.clear()
    t.cookies.set("dd_session", "9999999999.forged")
    assert t.get("/api/session").status_code == 401


def test_repeated_wrong_passphrases_are_throttled(world):
    t = app_client(world)
    for _ in range(10):
        t.post("/api/session", json={"passphrase": "nope"})
    assert t.post("/api/session", json={"passphrase": PASS}).status_code == 429


def test_lockouts_follow_the_client_behind_trusted_proxies(world):
    t = app_client(world, proxy_hops=2)  # Vercel, then Fly, each append an address

    def login(client_ip, passphrase="nope", forged=""):
        chain = ", ".join(x for x in (forged, client_ip, "76.76.21.1") if x)
        return t.post("/api/session", json={"passphrase": passphrase},
                      headers={"X-Forwarded-For": chain})

    for _ in range(10):
        login("203.0.113.5")
    assert login("203.0.113.5", PASS).status_code == 429
    assert login("198.51.100.7", PASS).status_code == 204  # someone else is fine
    # A caller-written entry to the left of the trusted ones changes nothing.
    assert login("203.0.113.5", PASS, forged="10.9.9.9").status_code == 429


def test_failed_logins_have_a_global_ceiling(world, monkeypatch):
    from datadraft import api

    monkeypatch.setattr(api, "LOGIN_FAILS_ALL", 5)
    t = app_client(world, proxy_hops=1)
    for i in range(5):  # five different (possibly forged) addresses
        t.post("/api/session", json={"passphrase": "nope"},
               headers={"X-Forwarded-For": f"10.0.0.{i}"})
    assert t.post("/api/session", json={"passphrase": PASS},
                  headers={"X-Forwarded-For": "10.0.0.99"}).status_code == 429


def test_health_check_needs_no_session(world):
    assert app_client(world).get("/healthz").json() == {"ok": True}


def test_leagues_off_the_allowlist_are_hidden(world):
    t = logged_in(world)
    assert t.get("/api/leagues/123456").status_code == 404
    summary = t.get("/api/leagues/fixture").json()
    assert summary["week"] == 8 and len(summary["teams"]) == len(world["raw"]["rosters"])


def test_ruling_then_progressive_court_then_public_page(world):
    fake = FakeClient([GOOD])
    t = logged_in(world, court_client=fake)
    r = t.post("/api/leagues/fixture/rulings", json=trade_body(world["raw"])).json()
    assert (r["verdict"], r["trade"]["me"]["delta"], r["trade"]["them"]["delta"]) == \
        ("REJECT", -1.19, 0.84)  # the pinned regression numbers
    assert len(r["slug"]) >= 22 and r["court_pending"] and fake.sent == []
    court = t.post(f"/api/rulings/{r['slug']}/court").json()
    assert court["for"][0]["evidence"][0]["id"] == "E2"
    assert "{E" not in court["for"][0]["text"]  # placeholders rendered
    assert t.post(f"/api/rulings/{r['slug']}/court").json() == court  # stored, not re-run
    assert len(fake.sent) == 1
    anon = app_client(world)
    page = anon.get(f"/api/public/rulings/{r['slug']}")
    assert page.status_code == 200 and page.headers["x-robots-tag"].startswith("noindex")
    body = page.json()
    assert body["verdict"] == "REJECT" and body["court"]["for"]
    assert "snapshot_id" not in body and "league_id" not in body
    assert anon.get("/api/public/rulings/nope").status_code == 404
    assert anon.get(f"/api/rulings/{r['slug']}").status_code == 401
    recent = t.get("/api/leagues/fixture/rulings").json()
    assert recent[0]["slug"] == r["slug"]


def test_receipts_grade_saved_rulings_and_link_them(world, monkeypatch):
    t = logged_in(world)
    assert t.get("/api/leagues/fixture/receipts").json()["grades"] == []
    r = t.post("/api/leagues/fixture/rulings", json=trade_body(world["raw"])).json()
    mid = t.get("/api/leagues/fixture/receipts").json()
    (g,) = mid["grades"]
    assert (g["slug"], g["verdict"], g["status"]) == (r["slug"], "REJECT", "pending")
    assert g["give"] == list(TRADE_NAMES[:2]) and mid["accuracy"] is None
    assert mid["min_weeks"] == 4
    # The season is over, so every horizon week is final; stats replay projections.
    import datadraft.api as api_mod
    real = api_mod.grade_ledger
    monkeypatch.setattr(api_mod, "grade_ledger",
                        lambda c, lg: real(c, lg, state={"season": "2099", "week": 1}))
    done = t.get("/api/leagues/fixture/receipts").json()
    (g,) = done["grades"]
    assert g["status"] == "graded" and g["weeks"] == r["trade"]["weeks"]
    assert g["correct"] is not None and done["graded"] == 1
    assert "calibration needs 5" in done["calibration_note"]
    assert app_client(world).get("/api/leagues/fixture/receipts").status_code == 401


def test_rate_limit_per_league(world):
    t = logged_in(world, rulings_per_hour=2)
    for _ in range(2):
        assert t.post("/api/leagues/fixture/rulings", json=trade_body(world["raw"])).status_code == 200
    assert t.post("/api/leagues/fixture/rulings", json=trade_body(world["raw"])).status_code == 429


def test_spend_cap_keeps_numbers_and_withholds_arguments(world):
    fake = FakeClient([GOOD])
    t = logged_in(world, court_client=fake, spend_cap=0.01)
    r = t.post("/api/leagues/fixture/rulings", json=trade_body(world["raw"])).json()
    court = t.post(f"/api/rulings/{r['slug']}/court").json()
    assert fake.sent == [] and "spend cap" in court["notice"] and court["for"] == []
    assert r["trade"]["me"]["delta"] == -1.19


def test_spend_is_recorded_and_counts_against_the_day(world):
    t = logged_in(world, court_client=FakeClient([GOOD, GOOD]), spend_cap=0.09)
    for _ in range(2):
        r = t.post("/api/leagues/fixture/rulings", json=trade_body(world["raw"])).json()
        last = t.post(f"/api/rulings/{r['slug']}/court").json()
    # A call's worst case is ~$0.084 ($0.08 of output + input), so the first fits under
    # $0.09 and spends $0.018; the second's worst case no longer fits in what's left.
    assert "spend cap" in last["notice"]
    spent = world["conn"].execute("select sum(cost_usd) from api_events where kind = 'llm'")
    assert round(spent.fetchone()[0], 3) == 0.018


def test_invalid_trade_returns_a_reason_panel(world):
    t = logged_in(world)
    raw = world["raw"]
    mine = raw["rosters"][0]["players"]
    r = t.post("/api/leagues/fixture/rulings", json={"give": [mine[0]], "get": [mine[1]]}).json()
    assert r["verdict"] == "INVALID" and "same roster" in r["reason"] and not r["court_pending"]


def test_sleeper_down_with_nothing_cached_is_a_503_with_retry(world):
    t = logged_in(world)
    world["conn"].execute("delete from payload_index")  # nothing to fall back on
    from datadraft.ingest import FetchError

    original = FakeSleeper._http

    def down(self, url):
        raise FetchError("down")

    FakeSleeper._http = down
    try:
        res = t.get("/api/leagues/fixture")
    finally:
        FakeSleeper._http = original
    assert res.status_code == 503 and res.json() == {"error": "Can't reach Sleeper right now.",
                                                     "retry": True}


def test_waivers_startsit_and_player_routes(world):
    t = logged_in(world)
    w = t.get("/api/leagues/fixture/waivers", params={"roster_id": 1}).json()
    assert {"picks", "considered", "weeks", "checked_at"} <= set(w)
    s = t.get("/api/leagues/fixture/startsit", params={"roster_id": 1}).json()
    assert s["week"] == 8 and len(s["slots"]) == 9  # the fixture's starting slots
    assert t.get("/api/leagues/fixture/waivers", params={"roster_id": 99}).status_code == 404
    p = pid(world["raw"], "MarShawn Lloyd")
    prof = t.get(f"/api/leagues/fixture/players/{p}").json()
    assert prof["name"] == "MarShawn Lloyd" and prof["projections"] and prof["roster_id"]
    assert t.get("/api/leagues/fixture/players/nobody").status_code == 404


def test_trade_ideas_help_both_lineups_and_open_as_rulings(world):
    t = logged_in(world)
    assert t.get("/api/leagues/fixture/trade-ideas?roster_id=99").status_code == 404
    out = t.get("/api/leagues/fixture/trade-ideas?roster_id=1").json()
    assert out["needs"] and 0 < out["scanned"] <= out["considered"]
    assert out["ideas"], "the recorded league has trades that help team 1"
    for i in out["ideas"]:
        assert i["me"]["delta"] > 0 and i["them"]["delta"] > 0
        assert i["verdict"] in ("ACCEPT", "TOSS-UP") and i["fills"]
    idea = out["ideas"][0]
    r = t.post("/api/leagues/fixture/rulings",
               json={"give": [p["id"] for p in idea["give"]],
                     "get": [p["id"] for p in idea["get"]]}).json()
    assert r["trade"]["me"]["delta"] == idea["me"]["delta"]  # same canonical numbers
    assert r["verdict"] in ("ACCEPT", "TOSS-UP", "COUNTER")
    assert app_client(world).get("/api/leagues/fixture/trade-ideas?roster_id=1") \
        .status_code == 401


def test_playoff_odds_for_the_league_and_a_ruling(world):
    t = logged_in(world)
    out = t.get("/api/leagues/fixture/odds").json()
    assert out["playoff_teams"] == 6 and out["weeks"] == list(range(8, 15))
    assert len(out["teams"]) == 12 and abs(sum(x["playoff"] for x in out["teams"]) - 6) < 1e-3
    assert out["teams"][0]["playoff"] >= out["teams"][-1]["playoff"]
    r = t.post("/api/leagues/fixture/rulings", json=trade_body(world["raw"])).json()
    odds = t.post(f"/api/rulings/{r['slug']}/odds").json()
    me, them = odds["sides"]
    assert (me["side"], them["side"]) == ("me", "them")
    assert me["before"]["playoff"] == next(x["playoff"] for x in out["teams"]
                                           if x["roster_id"] == me["before"]["roster_id"])
    assert abs(me["change"] - (me["after"]["playoff"] - me["before"]["playoff"])) < 1e-3
    assert app_client(world).post(f"/api/rulings/{r['slug']}/odds").status_code == 401


def test_discord_commands_answer_through_the_engine(world):
    from test_bot import PUBLIC, FakeHttp, signed

    http = FakeHttp()
    t = app_client(world, discord_public_key=PUBLIC, discord_league="fixture",
                   public_url="https://dd.example", http=http)

    def send(payload):
        raw, headers = signed(payload)
        return t.post("/api/discord/interactions", content=raw, headers=headers)

    raw, headers = signed({"type": 1})
    assert t.post("/api/discord/interactions", content=raw + b" ", headers=headers) \
        .status_code == 401  # body changed after signing
    assert send({"type": 1}).json() == {"type": 1}

    def command(name, **opts):
        r = send({"type": 2, "application_id": "app1", "token": "tok", "data": {
            "name": name, "options": [{"name": k, "value": v} for k, v in opts.items()]}})
        assert r.json() == {"type": 5}  # deferred within Discord's 3 s
        method, url, payload = http.calls[-1]
        assert method == "PATCH" and url.endswith("/webhooks/app1/tok/messages/@original")
        assert payload["allowed_mentions"] == {"parse": []}
        return payload

    trade = command("trade", trade=", ".join(TRADE_NAMES[:2]) + " for " + TRADE_NAMES[2])
    e = trade["embeds"][0]
    assert e["title"] == "✕ REJECT" and e["url"].startswith("https://dd.example/c/")
    assert e["fields"][0]["value"] == "−1.2 pts/wk"  # the pinned -1.19
    slug = e["url"].rsplit("/", 1)[1]
    assert app_client(world).get(f"/api/public/rulings/{slug}").json()["verdict"] == "REJECT"

    assert "Playoff odds" == command("odds")["embeds"][0]["title"]
    assert "No team matches" in command("ideas", team="nobody")["content"]
    ideas = command("ideas", team="1")["embeds"][0]
    assert ideas["title"].startswith("Trade ideas for") and ideas["fields"]
    assert "Accuracy:" in command("receipts")["embeds"][0]["description"]


def test_discord_endpoint_is_off_without_a_key(world):
    from test_bot import signed

    raw, headers = signed({"type": 1})
    assert app_client(world).post("/api/discord/interactions", content=raw,
                                  headers=headers).status_code == 404


def test_caveats_follow_the_fixed_severity_order():
    from types import SimpleNamespace

    notes = ["Depth-as-insurance not modeled (v1): uneven trades lean toward consolidation.",
             "Data is stale: projections are from 2026-10-27T08:00Z, over 30 h ago.",
             "Rosters as of 2026-10-29T08:00Z: Sleeper didn't respond."]
    res = SimpleNamespace(ruling=SimpleNamespace(notes=notes, delta=None),
                          snapshot=SimpleNamespace(preview=""), matrix={})
    assert [c["kind"] for c in caveats(res)] == ["stale_rosters", "stale_build", "depth"]


def test_preview_is_labeled_everywhere_a_ruling_is_shown(world, monkeypatch):
    from datadraft import bot

    raw = dict(world["raw"])
    raw["league"] = dict(raw["league"], season=str(int(raw["season"]) + 1))
    world["raw"] = raw
    monkeypatch.setenv("DATADRAFT_PREVIEW_LEAGUES", "fixture")
    t = logged_in(world, court_client=FakeClient([GOOD]))
    label = t.get("/api/leagues/fixture").json()["preview"]
    assert label.startswith("Preview: this league plays in")
    r = t.post("/api/leagues/fixture/rulings", json=trade_body(raw)).json()
    assert r["trade"] and r["preview"] == r["caveat"] == label
    t.post(f"/api/rulings/{r['slug']}/court")
    assert t.get("/api/leagues/fixture/receipts").json()["grades"] == []
    assert t.get("/api/leagues/fixture/odds").json()["preview"] == label
    t.cookies.clear()
    assert t.get(f"/api/public/rulings/{r['slug']}").json()["preview"] == label
    fields = bot.ruling(r, None)["embeds"][0]["fields"]
    assert fields[0] == {"name": "Preview", "value": label}
    assert "Caveat" not in [f["name"] for f in fields]
