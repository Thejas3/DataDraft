"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { NeedTeam, useLeague } from "@/components/league";
import { PosTeam } from "@/components/team";
import { api, ApiError, type Ruling, type TradeOut, type Verdict } from "@/lib/api";
import { signed, spoken, VERDICTS } from "@/lib/format";
import { useApi } from "@/lib/hooks";

type Idea = TradeOut & { fills: string[]; verdict: Verdict; uneven: boolean };
type Ideas = { ideas: Idea[]; needs: string[]; considered: number; scanned: number;
               weeks: number[]; notes: string[]; error?: string };

/** §8: trades that help both lineups, for the picked team. */
export function TradeIdeas() {
  return <NeedTeam><IdeaList /></NeedTeam>;
}

function IdeaList() {
  const { league, rosterId } = useLeague();
  const { data, error, loading, reload } = useApi<Ideas>(`/api/leagues/${league.league_id}/trade-ideas?roster_id=${rosterId}`);
  return (
    <>
      <p className="small" style={{ margin: 0 }}><Link href="/court">← Trade Court</Link></p>
      <h2>Trade ideas</h2>
      {loading && (
        <>
          <p className="slate" role="status">Checking trades with every team…</p>
          <ul className="list">{[0, 1, 2].map((i) => <li key={i}><div className="skel" /></li>)}</ul>
        </>
      )}
      {error && <p className="notice n-err row" role="alert">{error.message}{error.retry && <button className="btn btn-secondary" onClick={reload}>Retry</button>}</p>}
      {data?.error && <p className="notice n-warn">{data.error}</p>}
      {data && !data.error && (
        <>
          <p className="slate">
            Your weak spots: <b>{data.needs.join(", ") || "none"}</b> · {data.scanned} of {data.considered.toLocaleString()} possible trades checked in full
            {data.weeks.length > 0 && <> · weeks {data.weeks[0]}–{data.weeks[data.weeks.length - 1]}</>}
          </p>
          {data.ideas.length === 0 ? (
            <p className="notice n-info">No trade found that helps both lineups right now. Try again after waivers or injuries shake things up.</p>
          ) : (
            <ul className="list" aria-label="Trade ideas">
              {data.ideas.map((i) => <IdeaRow key={i.give.map((p) => p.id).join() + i.get.map((p) => p.id).join()} idea={i} />)}
            </ul>
          )}
          {data.ideas.some((i) => i.uneven) && (
            <p className="small slate">Depth-as-insurance isn&apos;t modeled yet, so uneven trades lean toward the side consolidating talent.</p>
          )}
          {data.notes.map((n, k) => <p key={k} className="notice n-warn">{n}</p>)}
        </>
      )}
    </>
  );
}

function IdeaRow({ idea }: { idea: Idea }) {
  const { league } = useLeague();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const v = VERDICTS[idea.verdict];

  async function rule() {
    setBusy(true);
    setErr(null);
    try {
      const r = await api<Ruling>(`/api/leagues/${league.league_id}/rulings`, {
        method: "POST", body: JSON.stringify({ give: idea.give.map((p) => p.id), get: idea.get.map((p) => p.id) }),
      });
      router.push(`/court/r/${r.slug}`);
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <li className="wrow">
      <div>
        <div className="slate">Send</div>
        {idea.give.map((p) => <div key={p.id}><span className="pname">{p.name}</span><PosTeam p={p} /></div>)}
        <div className="slate" style={{ marginTop: 8 }}>Get from {idea.them.team}</div>
        {idea.get.map((p) => <div key={p.id}><span className="pname">{p.name}</span><PosTeam p={p} /></div>)}
        <div className="row" style={{ gap: 8, marginTop: 6 }}>
          <span className={`tag v-${v.token} vword`}>Likely {v.word}</span>
          {idea.fills.map((f) => <span key={f} className="tag">fills {f}</span>)}
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn btn-secondary" disabled={busy} onClick={rule}>{busy ? "Ruling…" : "Rule on this"}</button>
          {err && <span className="err" role="alert">{err}</span>}
        </div>
      </div>
      <div className="small" style={{ textAlign: "right" }}>
        <div className="gainbig gain">
          <span aria-hidden="true">{signed(idea.me.delta)}</span>
          <span className="sr-only">You: {spoken(idea.me.delta)}</span>
        </div>
        <div className="slate" aria-hidden="true">you, pts/wk</div>
        <div style={{ marginTop: 6 }}>
          <b className="gain" aria-hidden="true">{signed(idea.them.delta)}</b>
          <span className="sr-only">Them: {spoken(idea.them.delta)}</span>
          <span className="slate" aria-hidden="true"> them</span>
        </div>
      </div>
    </li>
  );
}
