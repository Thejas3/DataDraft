// Types mirror src/datadraft/api.py. Sleeper text (team and player names) arrives raw;
// React escapes it when rendering (D8), and nothing here uses dangerouslySetInnerHTML.

export type Player = {
  id: string;
  name: string;
  positions: string[];
  team: string | null;
  injury_status: string | null;
  reserve?: boolean;
};

export type Side = {
  roster_id: number;
  team: string;
  delta: number;
  per_week: Record<string, number>;
  forced_drops: Player[];
};

export type TradeOut = {
  give: Player[];
  get: Player[];
  weeks: number[];
  me: Side;
  them: Side;
  they_likely: "yes" | "no";
};

export type Verdict = "ACCEPT" | "REJECT" | "TOSS-UP" | "COUNTER" | "INVALID" | "UNSUPPORTED";

export type Caveat = { kind: string; rank: number; text: string };

export type Ruling = {
  slug: string;
  verdict: Verdict;
  reason: string;
  band: number;
  trade: TradeOut | null;
  counter: TradeOut | null;
  copy_dm: string | null;
  caveat: string | null;
  caveats: Caveat[];
  paused: string | null;
  preview?: string | null; // set when a next-season league runs on this season's data
  as_of: { build: string; rosters: string };
  week: number;
  attribution: string;
  court?: Court | null;
  court_pending?: boolean;
  created_at?: string;
};

export type Evidence = { id: string; label: string; value: string | number };
export type Argument = { text: string; evidence: Evidence[] };
export type Court = {
  for: Argument[];
  against: Argument[];
  rationale: Argument[];
  notice: string | null;
};

export type Team = { roster_id: number; name: string; players: Player[] };
export type League = {
  league_id: string;
  name: string;
  season: string;
  sport: "nfl" | "nba";
  week: number;
  teams: Team[];
  rulings_saved: number;
  preview: string | null;
  as_of: { build: string; rosters: string };
  warnings: string[];
};

export type Status = { build_id: string | null; as_of: string | null; stale: boolean; age_h?: number };

export class ApiError extends Error {
  constructor(public status: number, message: string, public retry = false) {
    super(message);
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    credentials: "same-origin",
  });
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = body.detail ?? body.error ?? `Request failed (${res.status})`;
    throw new ApiError(res.status, msg, Boolean(body.retry));
  }
  return body as T;
}

export type Grade = {
  slug: string | null;
  verdict: Verdict;
  frozen_at: string;
  give: string[];
  get: string[];
  status: "graded" | "pending" | "ungradable" | "not graded";
  weeks: number[];
  projected: number;
  realized: number;
  them_projected: number;
  them_realized: number;
  correct: boolean | null;
  note: string;
};

export type Receipts = {
  correct: number;
  graded: number;
  accuracy: number | null;
  band: number;
  suggested_band: number | null;
  error_sd: number | null;
  typical_weeks: number | null;
  calibration_note: string;
  min_weeks: number;
  grades: Grade[];
};

export type TeamOdds = { roster_id: number; team: string; wins: number; mean_wins: number;
                         playoff: number; top_seed: number };
export type LeagueOdds = { weeks: number[]; sims: number; playoff_teams: number; teams: TeamOdds[];
                           notes: string[]; error?: string };
export type TradeOddsOut = {
  weeks: number[]; sims: number; playoff_teams: number; notes: string[]; error?: string;
  sides: { side: "me" | "them"; before: TeamOdds; after: TeamOdds; change: number }[];
};
