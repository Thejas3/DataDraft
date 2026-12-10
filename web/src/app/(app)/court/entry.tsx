"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";
import { NeedTeam, useLeague } from "@/components/league";
import { Stage, TeamName } from "@/components/team";
import { api, ApiError, type Player, type Ruling, type Team } from "@/lib/api";
import { names, pos, VERDICTS, when } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { nflTeam, teamVars } from "@/lib/teams";

type Recent = { slug: string; verdict: Ruling["verdict"]; trade: Ruling["trade"]; created_at: string };

export function TradeEntry() {
  return <NeedTeam><Entry /></NeedTeam>;
}

function Entry() {
  const { league, rosterId } = useLeague();
  const router = useRouter();
  const params = useSearchParams();
  const preGet = params.get("get");
  const mine = league.teams.find((t) => t.roster_id === rosterId)!;
  const owner = preGet ? league.teams.find((t) => t.players.some((p) => p.id === preGet)) : undefined;
  const [themId, setThemId] = useState<number | null>(owner && owner.roster_id !== rosterId ? owner.roster_id : null);
  const [give, setGive] = useState<string[]>([]);
  const [get, setGet] = useState<string[]>(owner && owner.roster_id !== rosterId && preGet ? [preGet] : []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const recent = useApi<Recent[]>(`/api/leagues/${league.league_id}/rulings?limit=3`);
  const them = league.teams.find((t) => t.roster_id === themId) ?? null;

  async function evaluate() {
    setBusy(true);
    setError(null);
    try {
      const r = await api<Ruling>(`/api/leagues/${league.league_id}/rulings`, {
        method: "POST", body: JSON.stringify({ give, get }),
      });
      router.push(`/court/r/${r.slug}`);
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, String(e)));
      setBusy(false);
    }
  }

  return (
    <>
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 24 }}>
        <h2 style={{ margin: 0 }}>Trade Court</h2>
        <Link className="btn btn-secondary" href="/court/ideas">Find trades for me</Link>
      </div>
      <div className="court">
        <Stage
          give={{ title: "You give", players: pick(mine, give), empty: "Tap players on your roster to send them.",
                  onRemove: (id) => setGive(give.filter((x) => x !== id)) }}
          get={{ title: "You get", note: them && <>from {them.name}</>, players: them ? pick(them, get) : [],
                 empty: them ? `Tap who you want from ${them.name}.` : "Choose a team to trade with, then who you want.",
                 onRemove: (id) => setGet(get.filter((x) => x !== id)) }}
        />
      </div>
      <div className="entry">
        <section className="side" aria-labelledby="mine-h">
          <h3 id="mine-h">{mine.name}</h3>
          <Roster team={mine} picked={give} onPick={setGive} />
        </section>
        <section className="side" aria-labelledby="them-h">
          <h3 id="them-h">{them?.name ?? "Their roster"}</h3>
          <label className="field" htmlFor="them">Trade with
            <select id="them" value={themId ?? ""} onChange={(e) => { setThemId(Number(e.target.value)); setGet([]); }}>
              <option value="" disabled>Pick a team</option>
              {league.teams.filter((t) => t.roster_id !== rosterId).map((t) => (
                <option key={t.roster_id} value={t.roster_id}>{t.name}</option>
              ))}
            </select>
          </label>
          {them && <Roster key={them.roster_id} team={them} picked={get} onPick={setGet} />}
        </section>
      </div>
      <div className="evalbar">
        <button className="btn btn-primary" disabled={busy || !give.length || !get.length} onClick={evaluate}>
          {busy ? "Ruling…" : "Evaluate"}
        </button>
        <span className="slate">
          {give.length && get.length && them ? <>{names(pick(mine, give))} for {names(pick(them, get))}</> : "Pick at least one player on each side."}
        </span>
      </div>
      {error && (
        <p className="notice n-err row" role="alert" style={{ marginTop: 16 }}>
          {error.message}
          {error.retry && <button className="btn btn-secondary" onClick={evaluate}>Retry</button>}
        </p>
      )}
      <section style={{ marginTop: 64 }} aria-labelledby="recent-h">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3 id="recent-h">Receipts: {league.rulings_saved} rulings saved</h3>
          <Link href="/court/receipts">See how they graded →</Link>
        </div>
        <ul className="list">
          {recent.data?.map((r) => (
            <li key={r.slug}>
              <Link href={`/court/r/${r.slug}`}>
                {VERDICTS[r.verdict].icon} {VERDICTS[r.verdict].word}
                {r.trade && <> · {names(r.trade.give)} for {names(r.trade.get)}</>}
              </Link>{" "}
              <span className="mono slate">{when(r.created_at)}</span>
            </li>
          ))}
          {recent.data?.length === 0 && <li className="slate">No rulings yet.</li>}
        </ul>
      </section>
    </>
  );
}

/** The picked players, in the order they were picked. */
function pick(team: Team, ids: string[]): Player[] {
  return ids.flatMap((id) => team.players.find((p) => p.id === id) ?? []);
}

const ORDER = ["QB", "RB", "WR", "TE", "K", "DEF"];
const rank = (p: Player) => { const i = ORDER.indexOf(p.positions[0]); return i < 0 ? ORDER.length : i; };

function Roster({ team, picked, onPick }: { team: Team; picked: string[]; onPick: (ids: string[]) => void }) {
  const [q, setQ] = useState("");
  const id = `filter-${team.roster_id}`;
  const shown = useMemo(() => {
    const k = q.trim().toLowerCase();
    const hit = (p: Player) => !k || p.name.toLowerCase().includes(k) || (nflTeam(p)?.name.toLowerCase().includes(k) ?? false);
    return team.players.filter((p) => !p.reserve && hit(p))
      .sort((a, b) => rank(a) - rank(b) || pos(a).localeCompare(pos(b)) || a.name.localeCompare(b.name));
  }, [team, q]);
  const toggle = (p: Player) => onPick(picked.includes(p.id) ? picked.filter((x) => x !== p.id) : [...picked, p.id]);
  return (
    <>
      <label className="field" htmlFor={id} style={{ marginTop: 12 }}>Filter by player or NFL team
        <input id={id} type="search" value={q} onChange={(e) => setQ(e.target.value)} />
      </label>
      <ul className="picklist">
        {shown.map((p) => (
          <li key={p.id}>
            <button aria-pressed={picked.includes(p.id)} onClick={() => toggle(p)} style={teamVars(p)}>
              <span className="pos">{pos(p)}</span>
              <span><b>{p.name}</b>{p.injury_status && <span className="tag" style={{ marginLeft: 8 }}>{p.injury_status}</span>}</span>
              <TeamName p={p} />
            </button>
          </li>
        ))}
        {!shown.length && <li className="slate" style={{ padding: "12px 4px" }}>No one on this roster matches.</li>}
      </ul>
    </>
  );
}
