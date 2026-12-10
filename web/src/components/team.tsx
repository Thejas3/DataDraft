import type { CSSProperties } from "react";
import type { Player } from "@/lib/api";
import { pos } from "@/lib/format";
import { nflTeam, teamVars } from "@/lib/teams";

type Teamed = Pick<Player, "team" | "positions">;

/** The player's NFL team, written in that team's color. */
export function TeamName({ p }: { p: Teamed }) {
  const t = nflTeam(p);
  if (!t) return <span className="slate">{p.team ?? "Free agent"}</span>;
  return <span className="team" style={teamVars(p)}>{t.name}</span>;
}

/** "RB, Detroit Lions" */
export function PosTeam({ p }: { p: Teamed }) {
  return <span className="posteam"><span className="slate">{pos(p)},</span> <TeamName p={p} /></span>;
}

/** "Jahmyr" over "Gibbs"; a defense reads "Philadelphia" over "Eagles D/ST". */
function split(p: Player): [string, string] {
  const t = nflTeam(p);
  if (t && p.positions.includes("DEF")) return [t.city, `${t.nick} D/ST`];
  const i = p.name.indexOf(" ");
  return i < 0 ? ["", p.name] : [p.name.slice(0, i), p.name.slice(i + 1)];
}

function Slab({ p, onRemove }: { p: Player; onRemove?: (id: string) => void }) {
  const [first, last] = split(p);
  const t = nflTeam(p);
  const style = { ...teamVars(p), "--len": Math.max(last.length, 5) } as CSSProperties;
  const body = (
    <>
      <span className="first">{first}</span>
      <span className="last">{last}</span>
      <span className="from">{pos(p)}, {t?.name ?? p.team ?? "free agent"}</span>
    </>
  );
  if (!onRemove) return <div className="slab" style={style}>{body}</div>;
  return (
    <button type="button" className="slab paint" style={style} onClick={() => onRemove(p.id)} aria-label={`Remove ${p.name}`}>
      {body}<span className="off" aria-hidden="true">Remove</span>
    </button>
  );
}

type SideProps = { title: string; note?: React.ReactNode; action?: React.ReactNode; players: Player[]; empty?: string; onRemove?: (id: string) => void };

/** Two painted ends of one field: what you give on the left, what you get on the right. */
export function Stage({ give, get, compact }: { give: SideProps; get: SideProps; compact?: boolean }) {
  return (
    <div className={`stage${compact ? " compact" : ""}`}>
      {[give, get].map((s) => (
        <section key={s.title} className="end" aria-label={s.title} data-many={s.players.length > 2 || undefined}>
          <div className="endhead"><h3>{s.title}</h3>{s.note && <span className="slate small">{s.note}</span>}{s.action && <span className="act">{s.action}</span>}</div>
          <div className="slabs">
            {s.players.map((p) => <Slab key={p.id} p={p} onRemove={s.onRemove} />)}
            {!s.players.length && <p className="bare"><span>{s.empty}</span></p>}
          </div>
        </section>
      ))}
    </div>
  );
}
