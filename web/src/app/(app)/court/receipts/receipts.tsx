"use client";

import Link from "next/link";
import { useLeague } from "@/components/league";
import type { Grade, Receipts } from "@/lib/api";
import { signed, spoken, VERDICTS, when } from "@/lib/format";
import { useApi } from "@/lib/hooks";

/** §9: every saved ruling, graded against what actually happened. */
export function ReceiptsList() {
  const { league } = useLeague();
  const { data, error, loading, reload } = useApi<Receipts>(`/api/leagues/${league.league_id}/receipts`);
  return (
    <>
      <p className="small" style={{ margin: 0 }}><Link href="/court">← Trade Court</Link></p>
      <h2>Receipts</h2>
      {loading && <ul className="list">{[0, 1, 2].map((i) => <li key={i}><div className="skel" /></li>)}</ul>}
      {error && <p className="notice n-err row" role="alert">{error.message}{error.retry && <button className="btn btn-secondary" onClick={reload}>Retry</button>}</p>}
      {data && <Summary r={data} />}
      {data && data.grades.length === 0 && (
        <p className="notice n-info">No rulings saved yet. Every ruling from <Link href="/court">Trade Court</Link> lands here and is graded once {data.min_weeks} of its weeks have been played.</p>
      )}
      {data && data.grades.length > 0 && (
        <ul className="list" aria-label="Saved rulings">
          {data.grades.map((g, i) => <Row key={`${g.frozen_at}-${i}`} g={g} min={data.min_weeks} />)}
        </ul>
      )}
      {data && data.grades.length > 0 && (
        <p className="small slate">
          Projected and actual are your lineup change in points per week over the weeks played so far.
          Both rosters get their best possible lineup each week, so nobody&apos;s start/sit mistakes count.
          Accept and Counter are right if you came out ahead; Reject is right if you didn&apos;t.
        </p>
      )}
    </>
  );
}

function Summary({ r }: { r: Receipts }) {
  return (
    <div className="deltas receipts-summary">
      <div className="delta">
        {r.accuracy === null ? "—" : `${Math.round(r.accuracy * 100)}%`}
        <small>{r.graded ? `${r.correct} of ${r.graded} rulings right` : "nothing graded yet"}</small>
      </div>
      <div className="delta">
        ±{r.band.toFixed(1)}
        <small>
          {r.suggested_band === null
            ? "verdict band, pts/wk (calibrates after 5 graded rulings)"
            : `verdict band; results suggest ±${r.suggested_band.toFixed(1)}`}
        </small>
      </div>
    </div>
  );
}

function Row({ g, min }: { g: Grade; min: number }) {
  const v = VERDICTS[g.verdict];
  const trade = <>{g.give.join(", ")} for {g.get.join(", ")}</>;
  const played = g.weeks.length > 0 && (g.status === "graded" || g.status === "pending");
  return (
    <li className="wrow">
      <div>
        <b className={`v-${v.token} vword`}>{v.icon} {v.word}</b>{" · "}
        {g.slug ? <Link href={`/court/r/${g.slug}`}>{trade}</Link> : trade}
        <div className="row" style={{ gap: 8, marginTop: 6 }}>
          <Result g={g} min={min} />
          <span className="mono slate">ruled {when(g.frozen_at)}</span>
        </div>
      </div>
      {played && (
        <div className="small" style={{ textAlign: "right" }}>
          <div>
            <span className="slate">Projected </span>
            <b className={g.projected >= 0 ? "gain" : "loss"} aria-hidden="true">{signed(g.projected)}</b>
            <span className="sr-only">{spoken(g.projected)}</span>
          </div>
          <div>
            <span className="slate">Actual </span>
            <b className={g.realized >= 0 ? "gain" : "loss"} aria-hidden="true">{signed(g.realized)}</b>
            <span className="sr-only">{spoken(g.realized)}</span>
          </div>
          <div className="slate">pts/wk · {g.weeks.length} wk{g.weeks.length === 1 ? "" : "s"}</div>
        </div>
      )}
    </li>
  );
}

function Result({ g, min }: { g: Grade; min: number }) {
  if (g.correct === true) return <span className="tag tag-right">Right</span>;
  if (g.correct === false) return <span className="tag tag-wrong">Wrong</span>;
  if (g.status === "pending") return <span className="tag">{g.weeks.length} of {min} weeks played</span>;
  if (g.verdict === "TOSS-UP" && g.status === "graded") return <span className="tag">Not graded: toss-up</span>;
  return <span className="tag" title={g.note}>{g.status === "ungradable" ? "Can't grade" : "Not graded"}</span>;
}
