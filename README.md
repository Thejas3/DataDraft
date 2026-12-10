# DataDraft

Trade rulings for Sleeper redraft leagues (NFL, and NBA points leagues). It scores every remaining week with your
league's own scoring and lineup slots, then rules ACCEPT, REJECT, TOSS-UP or COUNTER.

![Signing in, picking a trade, and getting a REJECT ruling with its evidence and playoff odds](docs/demo.gif)

<sub>Recorded on the test league (anonymized team names, real players) with `npm run demo`
in `web/`, then `python scripts/make_gif.py web/demo/frames docs/demo.gif`. The court's
for/against sentences here come from a template filled with the ruling's evidence, not
from Claude, so the demo runs offline.</sub>

```
python3.13 -m venv .venv && .venv/bin/pip install -e '.[dev]'

datadraft leagues <sleeper_username>          # find your league id
datadraft trade <league_id> "A, B for C"      # you send A and B, you get C
datadraft waivers <league_id> --team <you>    # best adds, and who to drop for them
datadraft startsit <league_id> --team <you>   # this week's best lineup
datadraft find <league_id> --team <you>       # trades that help both lineups
datadraft odds <league_id> [--trade "A for B"] # playoff odds, with and without a trade
datadraft grade                               # how saved rulings did against actuals
datadraft calibrate [--sport nba]             # re-measure the odds' spread and absence rates
```

`--team` takes your Sleeper username, team name or roster number. Waivers checks the top
50 free agents against your bench and labels each one free agent or waivers ("best add
if you win the claim"); FAAB bids aren't modeled. Start/sit leaves players whose games
have kicked off in their slots with their actual points and only fills the open slots.

Your team is whichever roster holds A and B, so anyone in the league can run it.
Set `ANTHROPIC_API_KEY` to add the court's sourced for/against arguments; without it
the ruling and numbers still print.

## NBA

NBA points leagues get trade rulings (verdict, counteroffer, court arguments, ledger),
trade ideas, waivers, start/sit and playoff odds, in the CLI, API, web app and Discord. `datadraft leagues` lists both
sports; every other command takes an NBA league id as is.

Sleeper projects NBA games one at a time and lineups are set daily, so a team's week
is the sum of each game day's best lineup from the players who play that day (PG, SG,
SF, PF, C, G, F and UTIL slots; multi-position players fit wherever they're eligible).
Games that have tipped off are gone, and each tool counts from its own day: a trade
from when it clears, a free agent from today, a recently dropped player from tomorrow. IR and out-for-season zero the rest of
the year; Out zeroes the rest of this week. Trade ideas rank swaps by what each player
adds to or costs each side's real daily lineups, then rule on the best 100 in full.

Waivers check the best free agents against the four players your daily lineups would
miss least, so a player with more games can beat a better one with fewer. Start/sit
sets the next lineup to lock: today's while any of today's games is still to tip off
(players already in a game stay put), else the next game day. "Today" is US Eastern,
as Sleeper's NBA dates are.

Playoff odds simulate every remaining game: each score is drawn around its projection,
players miss games at rates measured from past seasons (more often the further ahead the
game), and each day's lineup is set from whoever plays. The current week starts from the points Sleeper has already counted. Trade
odds keep the old rosters until the trade would clear.

`datadraft grade` and the receipts page grade NBA rulings the way they were made: each
finished game day gets a hindsight-best lineup from that day's box scores, starting
from the day the trade would have cleared.

NBA needs no daily build; snapshots come straight from Sleeper and reload offline like
NFL ones.

Category leagues (head-to-head 8-cat, 9-cat and the like) are out of scope for now.
Sleeper basketball appears to be points-only: its scoring settings are point values per
stat, and no category format could be found in its API or help pages. A league with no
point values is refused ("NBA category leagues aren't supported yet") rather than valued
wrongly. If Sleeper adds categories, building them needs a real league's settings first.

## Storage: files or Postgres

Without `DATABASE_URL`, each `trade` fetches Sleeper directly and caches raw payloads
under `~/.datadraft` (Milestone 1).

With `DATABASE_URL`, rulings sit on a **daily build** in Postgres: Sleeper projections
and players plus nflverse stats, injuries, schedules and the Sleeper-to-nflverse ID
crosswalk. Rosters are still fetched live for every ruling.

```
docker compose up -d
export DATABASE_URL=postgresql://datadraft:datadraft@localhost:5433/datadraft
export DATADRAFT_LEAGUES=<league_id>          # leagues the build keeps players for
datadraft db init
datadraft pipeline                            # once a day, ~08:00 UTC
datadraft status                              # current build, age, guard result
datadraft trade <league_id> "A, B for C"
datadraft compare <league_id> --weeks 6-8     # backtest Sleeper vs the baseline
```

In this mode, a player-week Sleeper didn't project uses an nflverse baseline instead:
expected stats from the last 4 games blended with season to date, or a trailing
average for K and DEF. If Sleeper's projections fail the daily sanity check, the
baseline covers every cell and the ruling says so. Injured players are zeroed for
the typical absence for their body part, learned from injury reports since 2015, and
IR players for at least the rest of the 4-game minimum.

In either mode, this week's Questionable players count at about two-thirds of their
projection (about half for QBs, half of whom sit) and Doubtful players at 2%: the share
of points such players actually scored from 2019 to 2025. Sleeper's own projections
barely discount a Questionable player, so the cut applies to them too.
`datadraft calibrate --availability` re-measures it.

A build is published only after it passes validation, and the previous build stays
current if a day fails. The last 14 builds are kept. Projections older than 30 h show a
stale notice. `.github/workflows/daily.yml` runs the pipeline on a schedule; it needs
the `DATABASE_URL` and `DATADRAFT_LEAGUES` repo secrets.

### Previewing a next-season league

Sleeper opens next season's leagues while this one is still being played, and the daily
build skips them. To try a drafted one early, name it:

```
export DATADRAFT_PREVIEW_LEAGUES=<league_id>  # comma-separated; also list it in DATADRAFT_LEAGUES
datadraft pipeline
```

The league then runs on this season's players and projections, with its trade deadline
ignored. Every result says it is a preview, and preview rulings are never graded. The
setting stops having any effect once Sleeper reaches the league's own season.

## HTTP API

```
export DATADRAFT_PASSPHRASE=<shared with your league>  DATADRAFT_SECRET=<random string>
datadraft serve --port 8000
```

Only leagues in `DATADRAFT_LEAGUES` are served, behind the shared passphrase
(`POST /api/session`). A trade ruling returns its numbers right away
(`POST /api/leagues/{id}/rulings`), and the cited arguments come from a second call
(`POST /api/rulings/{slug}/court`). Each ruling gets an unlisted link; its public,
read-only view is `GET /api/public/rulings/{slug}`. Also: `/api/leagues/{id}`,
`.../waivers?roster_id=`, `.../startsit?roster_id=`, `.../players/{player_id}`,
`/api/status`.

Limits: `DATADRAFT_RULINGS_PER_HOUR` per league (default 30) and a daily Claude spend
cap, `DATADRAFT_SPEND_CAP` dollars (default 2). Past the cap, rulings keep their numbers
and say the arguments are unavailable today. Court calls use Claude's server-side
refusal fallback. Set `DATADRAFT_COOKIE_SECURE=1` behind HTTPS.

## Web app

`web/` is the Next.js front end: Trade Court, Waivers, Start/Sit, Players, and a public
card page per ruling (`/c/:slug`, with a PNG card and link preview). Run the API, then
`cd web && npm install && DATADRAFT_API_URL=http://127.0.0.1:8000 npm run dev`.
See `web/README.md`.

Not supported yet: keeper/dynasty leagues, draft picks or FAAB in trades, IDP slots.

Run the tests with `.venv/bin/pytest`. The Postgres tests need the compose database
(or `DATADRAFT_TEST_DATABASE_URL`) and skip without it.

Data: nflverse (CC BY 4.0), Sleeper.

## Deploying

Web app on Vercel, API on Fly.io, Postgres on Neon, the daily build on GitHub Actions:
step by step in [docs/deploy.md](docs/deploy.md).

## Discord bot

Slash commands in your league's server: `/trade A, B for C`, `/odds`, `/ideas team:<you>`
and `/receipts`. The bot runs inside the API over Discord's HTTP interactions endpoint,
so there's nothing else to host.

1. Create an application at discord.com/developers. Note its application id and
   public key, add a bot and copy its token, then invite it with the
   `applications.commands` scope.
2. Register the commands (`--guild` makes them appear instantly in one server):
   ```
   DISCORD_APP_ID=... DISCORD_BOT_TOKEN=... datadraft discord register --guild <server id>
   ```
3. Start the API with `DISCORD_PUBLIC_KEY`, `DISCORD_LEAGUE=<sleeper league id>` and
   `DATADRAFT_PUBLIC_URL=https://<your host>` (for share-card links), then set
   `https://<your host>/api/discord/interactions` as the Interactions Endpoint URL.

Requests without Discord's signature are refused. Rulings made in Discord are saved and
count toward the league's hourly limit like any other. Messages escape names typed by
leaguemates and never ping anyone.
