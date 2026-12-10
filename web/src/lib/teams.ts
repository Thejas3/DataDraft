// NFL team names and colors. `ground` and `trim` paint a slab. `day` and `night` seed the
// text color on light and dark pages: the team's most recognizable color, moved toward
// black or white only as far as it takes to read (WCAG AA, 4.5:1).
import type { CSSProperties } from "react";
import type { Player } from "./api";

type Raw = [city: string, nick: string, ground: string, trim: string, day: string, night: string];

const RAW: Record<string, Raw> = {
  ARI: ["Arizona", "Cardinals", "#97233f", "#ffb612", "#97233f", "#e0567a"],
  ATL: ["Atlanta", "Falcons", "#a71930", "#000000", "#a71930", "#e8475f"],
  BAL: ["Baltimore", "Ravens", "#241773", "#9e7c0c", "#241773", "#8f7ff0"],
  BUF: ["Buffalo", "Bills", "#00338d", "#c60c30", "#00338d", "#5b8def"],
  CAR: ["Carolina", "Panthers", "#0085ca", "#101820", "#0085ca", "#0085ca"],
  CHI: ["Chicago", "Bears", "#0b162a", "#c83803", "#c83803", "#f0622b"],
  CIN: ["Cincinnati", "Bengals", "#fb4f14", "#000000", "#fb4f14", "#fb4f14"],
  CLE: ["Cleveland", "Browns", "#311d00", "#ff3c00", "#5c3600", "#ff5a26"],
  DAL: ["Dallas", "Cowboys", "#003594", "#869397", "#003594", "#9fb4cc"],
  DEN: ["Denver", "Broncos", "#002244", "#fb4f14", "#d1400c", "#fb6a38"],
  DET: ["Detroit", "Lions", "#0076b6", "#b0b7bc", "#0076b6", "#3ba5e0"],
  GB: ["Green Bay", "Packers", "#203731", "#ffb612", "#23583f", "#ffb612"],
  HOU: ["Houston", "Texans", "#03202f", "#a71930", "#03202f", "#e8475f"],
  IND: ["Indianapolis", "Colts", "#002c5f", "#a2aaad", "#002c5f", "#6fa0dc"],
  JAX: ["Jacksonville", "Jaguars", "#006778", "#d7a22a", "#006778", "#2fb3c7"],
  KC: ["Kansas City", "Chiefs", "#e31837", "#ffb81c", "#e31837", "#ff5069"],
  LAC: ["Los Angeles", "Chargers", "#0079bd", "#ffc20e", "#0080c6", "#ffc20e"],
  LAR: ["Los Angeles", "Rams", "#003594", "#ffa300", "#003594", "#ffa300"],
  LV: ["Las Vegas", "Raiders", "#000000", "#a5acaf", "#000000", "#b9c0c3"],
  MIA: ["Miami", "Dolphins", "#008e97", "#fc4c02", "#008e97", "#1fb8c2"],
  MIN: ["Minnesota", "Vikings", "#4f2683", "#ffc62f", "#4f2683", "#b48be6"],
  NE: ["New England", "Patriots", "#002244", "#c60c30", "#002244", "#f04a68"],
  NO: ["New Orleans", "Saints", "#101820", "#d3bc8d", "#7d6835", "#d3bc8d"],
  NYG: ["New York", "Giants", "#0b2265", "#a71930", "#0b2265", "#7a97e6"],
  NYJ: ["New York", "Jets", "#125740", "#ffffff", "#125740", "#3fb98c"],
  PHI: ["Philadelphia", "Eagles", "#004c54", "#a5acaf", "#004c54", "#4fb0ba"],
  PIT: ["Pittsburgh", "Steelers", "#101820", "#ffb612", "#8a6200", "#ffb612"],
  SEA: ["Seattle", "Seahawks", "#002244", "#69be28", "#3f7d12", "#69be28"],
  SF: ["San Francisco", "49ers", "#aa0000", "#b3995d", "#aa0000", "#f25555"],
  TB: ["Tampa Bay", "Buccaneers", "#d50a0a", "#34302b", "#d50a0a", "#ff5a52"],
  TEN: ["Tennessee", "Titans", "#0c2340", "#4b92db", "#2f6fb3", "#6aa9ea"],
  WAS: ["Washington", "Commanders", "#5a1414", "#ffb612", "#5a1414", "#ffb612"],
};

const rgb = (h: string) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const lum = (h: string) => {
  const [r, g, b] = rgb(h).map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
export const contrast = (a: string, b: string) => {
  const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m);
  return (x + 0.05) / (y + 0.05);
};
/** Move a color toward `to` in 2% steps until it reads on `on`. */
function readable(c: string, on: string, to: 0 | 255): string {
  for (let k = 0; k <= 1; k += 0.02) {
    const h = "#" + rgb(c).map((v) => Math.round(v + (to - v) * k).toString(16).padStart(2, "0")).join("");
    if (contrast(h, on) >= 4.5) return h;
  }
  return to ? "#ffffff" : "#000000";
}

// The hardest grounds team text sits on: globals.css --counter-tint by day, --tossup-tint by night.
export const DAY = "#e8eef6", NIGHT = "#1a2232";

export type NflTeam = { city: string; nick: string; name: string; ground: string; text: string; trim: string;
                        day: string; night: string };

export const TEAMS: Record<string, NflTeam> = Object.fromEntries(Object.entries(RAW).map(
  ([code, [city, nick, ground, trim, day, night]]) => [code, {
    city, nick, name: `${city} ${nick}`, ground, trim,
    text: contrast("#ffffff", ground) >= 4.5 ? "#ffffff" : "#0b0f17",
    day: readable(day, DAY, 0), night: readable(night, NIGHT, 255),
  }]));

// NBA leagues share some codes (ATL, CHI, DET...), so go by the player's positions.
const NBA = new Set(["PG", "SG", "SF", "PF", "C", "G", "F"]);

type Teamed = Pick<Player, "team" | "positions">;

export function nflTeam(p: Teamed): NflTeam | null {
  if (!p.team || p.positions.some((x) => NBA.has(x))) return null;
  return TEAMS[p.team] ?? null;
}

/** CSS variables for anything painted or lettered in the player's team colors. */
export function teamVars(p: Teamed): CSSProperties {
  const t = nflTeam(p);
  return (t ? { "--tg": t.ground, "--tt": t.text, "--trim": t.trim, "--day": t.day, "--night": t.night } : {}) as CSSProperties;
}
