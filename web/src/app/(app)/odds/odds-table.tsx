"use client";

import { useLeague } from "@/components/league";
import type { LeagueOdds } from "@/lib/api";
import { pct } from "@/lib/format";
import { useApi } from "@/lib/hooks";

export function OddsTable() {
  const { league, rosterId } = useLeague();
  const { data, error, loading, reload } = useApi<LeagueOdds>(`/api/leagues/${league.league_id}/odds`);
  return (
    <>
      <h2>Playoff odds</h2>
      {loading && (
        <>
          <p className="slate" role="status">Simulating the rest of the season…</p>
          <ul className="list">{[0, 1, 2, 3].map((i) => <li key={i}><div className="skel" /></li>)}</ul>
        </>
      )}
      {error && <p className="notice n-err row" role="alert">{error.message}{error.retry && <button className="btn btn-secondary" onClick={reload}>Retry</button>}</p>}
      {data?.error && <p className="notice n-warn">{data.error}</p>}
      {data && !data.error && (
        <>
          <p className="slate">
            {data.sims.toLocaleString()} simulated seasons over the real remaining matchups (weeks {data.weeks[0]}–{data.weeks[data.weeks.length - 1]}) · top {data.playoff_teams} make the playoffs
          </p>
          <table className="odds-table">
            <thead>
              <tr><th scope="col">Team</th><th scope="col">Wins now</th><th scope="col">Projected wins</th><th scope="col">Playoffs</th><th scope="col">Top seed</th></tr>
            </thead>
            <tbody>
              {data.teams.map((t, i) => (
                <tr key={t.roster_id} className={[t.roster_id === rosterId ? "mine" : "", i === data.playoff_teams - 1 ? "cutline" : ""].join(" ").trim() || undefined}
                    aria-current={t.roster_id === rosterId ? "true" : undefined}>
                  <th scope="row">{t.team}</th>
                  <td>{t.wins}</td>
                  <td>{t.mean_wins.toFixed(1)}</td>
                  <td><b>{pct(t.playoff)}</b><span className="bar" aria-hidden="true"><span style={{ width: `${t.playoff * 100}%` }} /></span></td>
                  <td>{pct(t.top_seed)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="small slate">
            {league.sport === "nba"
              ? "Every game is simulated: each player's score is drawn around his projection, players miss games at rates measured from past seasons, and each day's lineup is set from whoever plays,"
              : "Each player's weekly score is drawn around his projection, and players miss weeks at rates measured from past seasons (higher the further ahead),"}
            {" "}so a deep bench helps. The gold line marks the playoff cut.
          </p>
          {data.notes.map((n, k) => <p key={k} className="notice n-warn">{n}</p>)}
        </>
      )}
    </>
  );
}
