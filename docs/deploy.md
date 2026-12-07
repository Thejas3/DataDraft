# Deploying DataDraft

Four pieces, each on the service the design doc picked:

| Piece | Where | What it does |
|---|---|---|
| Web app (Next.js) | Vercel | The pages. Proxies `/api/*` to the API, so the session cookie stays on one site. |
| API (FastAPI) | Fly.io | Rulings, waivers, odds, the Discord endpoint. `Dockerfile` + `fly.toml`. |
| Database | Neon (Postgres) | Builds, snapshots, rulings, the ledger. |
| Daily build | GitHub Actions | `daily.yml`, 08:00 UTC: Sleeper + nflverse into a new build. NFL only; NBA reads Sleeper live. |

Costs, roughly: Neon's and Vercel's free tiers cover a league or two. Fly bills by usage:
one always-on `shared-cpu-1x` machine with 1 GB is a few dollars a month (check
fly.io/docs/about/pricing for current rates). The API stays on because Discord gives the
bot 3 seconds to answer, which a cold start can miss. Without Discord you can set
`auto_stop_machines = "stop"` and `min_machines_running = 0` in `fly.toml` and pay
less, at the cost of a slow first page load.

You need accounts at neon.tech, fly.io and vercel.com, plus `flyctl` installed
(`brew install flyctl`). Steps run from the repo root.

## 1. Database (Neon)

1. Create a project in the region nearest Fly's `iad` (AWS us-east-1).
2. Copy the **pooled** connection string (host has `-pooler`, ends in `?sslmode=require`).
   The API opens one connection per worker thread, and pooling keeps that cheap.

The tables are created by the API's release step (`datadraft db init`) on first deploy.

## 2. API (Fly.io)

```
fly auth login
fly launch --no-deploy --copy-config --name <your-app-name>   # updates `app` in fly.toml
fly secrets set \
  DATABASE_URL='<neon pooled url>' \
  DATADRAFT_PASSPHRASE='<long passphrase leaguemates will type>' \
  DATADRAFT_SECRET="$(openssl rand -hex 32)" \
  DATADRAFT_LEAGUES='<sleeper league id>[,<another>]'
fly deploy
curl https://<your-app-name>.fly.dev/healthz        # {"ok":true}
```

Optional secrets:

- `ANTHROPIC_API_KEY`: the court's for/against arguments. Without it rulings still
  work, minus the arguments. `DATADRAFT_SPEND_CAP` (default 2) caps daily spend in USD.
- Discord, see step 5.

Use a passphrase of four or more random words. Login lockouts are per caller (10 misses
per 15 minutes), with a ceiling of 100 misses per 15 minutes across everyone. Signed-in
sessions keep working while a lockout is on.

`DATADRAFT_PROXY_HOPS=2` in `fly.toml` tells the API that Vercel and Fly each add one
address to `X-Forwarded-For`, so lockouts follow the real caller instead of Vercel's
servers. If you call the API without Vercel in front, set it to `1`.

## 3. First data (GitHub Actions)

In the GitHub repo, under Settings → Secrets and variables → Actions, add:

- `DATABASE_URL`: the same Neon URL.
- `DATADRAFT_LEAGUES`: the same league ids.

Then run **daily-build** once by hand (Actions → daily-build → Run workflow). From then
on it runs every morning. An NBA-only setup has nothing to build and says so; NBA
leagues work without it.

## 4. Web app (Vercel)

1. Import the GitHub repo and set **Root Directory** to `web`.
2. Add the environment variable `DATADRAFT_API_URL=https://<your-app-name>.fly.dev`.
3. Deploy. Open the site and sign in with the passphrase.

Vercel redeploys the web app on every push to `main`.

## 5. Discord (optional)

Follow the README's Discord section, with:

- `fly secrets set DISCORD_PUBLIC_KEY=<from the developer portal> DISCORD_LEAGUE=<league id> DATADRAFT_PUBLIC_URL=https://<your vercel domain>`
- Interactions Endpoint URL: `https://<your-app-name>.fly.dev/api/discord/interactions`

Discord sends a signed test request when you save the URL; the API must be up by then.

## 6. Automatic API deploys

`deploy.yml` deploys the API after CI passes on `main`. Create a deploy token with
`fly tokens create deploy` and add it as the repo secret `FLY_API_TOKEN`. Until it
exists, the workflow skips itself.

## Checking it

- `https://<api>/healthz` answers `{"ok":true}`.
- The web app's league page loads, and there's no "stale projections" banner after the
  first daily build.
- `fly logs` shows requests; `datadraft status` (run locally with the Neon
  `DATABASE_URL`) shows the current build and each league's projection guard.
