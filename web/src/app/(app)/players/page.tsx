"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { useLeague } from "@/components/league";
import { TeamName } from "@/components/team";
import { pos } from "@/lib/format";
import { nflTeam } from "@/lib/teams";

/** Every rostered player, filed under the NFL team he plays for. */
export default function PlayersPage() {
  const { league } = useLeague();
  const [q, setQ] = useState("");
  const all = useMemo(() => league.teams.flatMap((t) => t.players.map((p) => ({
    ...p, owner: t.name, club: nflTeam(p)?.name ?? p.team ?? "Free agents",
  }))), [league]);
  const k = q.trim().toLowerCase();
  const shown = all.filter((p) => !k || p.name.toLowerCase().includes(k) || p.club.toLowerCase().includes(k));
  const clubs = [...new Set(shown.map((p) => p.club))].sort();
  return (
    <>
      <h2>Players</h2>
      <label className="field" htmlFor="psearch" style={{ maxWidth: 420, marginTop: 24 }}>Search by player or NFL team
        <input id="psearch" type="search" value={q} onChange={(e) => setQ(e.target.value)} />
      </label>
      <div className="clubs">
        {clubs.map((c) => {
          const ps = shown.filter((p) => p.club === c);
          return (
            <section key={c} aria-label={c}>
              <h3><TeamName p={ps[0]} /></h3>
              <ul>
                {ps.map((p) => (
                  <li key={p.id}><Link href={`/players/${p.id}`}>{p.name}</Link> <span className="slate small">{pos(p)}, {p.owner}</span></li>
                ))}
              </ul>
            </section>
          );
        })}
      </div>
      {!shown.length && <p className="slate">No rostered player matches “{q.trim()}”.</p>}
    </>
  );
}
