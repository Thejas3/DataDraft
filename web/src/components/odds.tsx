"use client";

import { useEffect, useState } from "react";
import { api, ApiError, type TradeOddsOut } from "@/lib/api";
import { pct, pctChange } from "@/lib/format";

/** Playoff odds without and with a saved ruling's trade, loaded after the verdict. */
export function RulingOdds({ slug }: { slug: string }) {
  const [data, setData] = useState<TradeOddsOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let gone = false;
    api<TradeOddsOut>(`/api/rulings/${slug}/odds`, { method: "POST" })
      .then((d) => { if (!gone) setData(d); })
      .catch((e) => { if (!gone) setError(e instanceof ApiError ? e.message : String(e)); });
    return () => { gone = true; };
  }, [slug]);

  return (
    <section className="odds-panel" aria-labelledby="odds-h" aria-busy={!data && !error}>
      <h3 id="odds-h">Playoff odds</h3>
      {!data && !error && <p className="slate small" role="status">Simulating the rest of the season…</p>}
      {(error || data?.error) && <p className="slate small">Odds unavailable: {error ?? data?.error}</p>}
      {data && !data.error && (
        <>
          <div className="deltas" style={{ marginTop: 8 }}>
            {data.sides.map((s) => (
              <div key={s.side} className="delta odds-delta">
                <span aria-hidden="true">{pct(s.before.playoff)} → {pct(s.after.playoff)}</span>
                <span className="sr-only">{s.before.team}: {pct(s.before.playoff)} without the trade, {pct(s.after.playoff)} with it</span>
                <small>
                  {s.side === "me" ? "You" : s.before.team}
                  {" · "}<span className={s.change > 0.005 ? "gain" : s.change < -0.005 ? "loss" : ""}>{pctChange(s.change)}</span>
                </small>
              </div>
            ))}
          </div>
          <p className="small slate" style={{ marginBottom: 0 }}>
            {data.sims.toLocaleString()} simulated seasons over weeks {data.weeks[0]}–{data.weeks[data.weeks.length - 1]}, the same ones with and without the trade.
            Random injuries are included, so bench depth counts here even though it doesn&apos;t in the points above.
          </p>
          {data.notes.map((n, i) => <p key={i} className="small slate" style={{ marginBottom: 0 }}>{n}</p>)}
        </>
      )}
    </section>
  );
}
