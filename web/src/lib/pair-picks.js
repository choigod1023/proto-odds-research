import { gamePicks, savedGamePick } from "./game-pick.js";
import { decisionFrozen, gamePhase, scheduledAt } from "./match-status.js";

// Leagues of the 2024-2026 replay (info-research/twofold/combo.py) behind the figures shown with the pairs.
export const HOME_LEAGUES = new Set(["KBL", "WKBL", "KBO", "NPB", "KOVO남", "KOVO여", "K리그1", "K리그2",
  "J1리그", "J1백년", "J2리그", "J2J3백년", "A리그", "ACLE", "ACL2", "남농EASL", "박신자컵", "남농아컵", "여농아컵"]);

/** Picks below this chance are never offered as the day's games (info-research/twofold/floor25.py). */
export const PAIR_FLOOR = 0.75;
// KBL picks facing a team whose starter misses his first game: 59 at 65% or more hit 86.4% (info-research/twofold/absence32).
// WKBL and volleyball stay at PAIR_FLOOR: no usable past records to test them (info-research/twofold/absence35).
const NEWS_FLOOR = 0.65;

const teams = (game) => [game.sport, game.date, game.home, game.away].join("|");
const floor2 = (value) => Math.floor(value * 100 + 1e-9) / 100;

export function pairValue(legs) {
  const [a, b] = legs;
  const odds = floor2(a.option.배당 * b.option.배당);
  const both = a.probability * b.probability;
  return { legs, odds, both, any: 1 - (1 - a.probability) * (1 - b.probability),
    comboReturn: both * odds - 1,
    singleReturn: (a.probability * a.option.배당 + b.probability * b.option.배당) / 2 - 1 };
}

const best = (rows) => {
  const seen = new Set();
  const legs = [...rows].sort((a, b) => Number(b.starterOut === "with") - Number(a.starterOut === "with")
    || b.probability - a.probability || a.start - b.start)
    .filter((row) => !seen.has(row.event) && seen.add(row.event)).slice(0, 2);
  return legs.length === 2 ? pairValue(legs) : legs.length === 1 ? { legs } : null;
};

/** Up to two likeliest picks of each day, and pairs of each kickoff time, always from one round. */
export function pairPicks(games, markets, now) {
  const days = new Map();
  for (const game of games || []) {
    const start = scheduledAt(game);
    if (start == null || !HOME_LEAGUES.has(game.league) || game.status === "배당대기" || game._liveOddsChanged || game._liveStarted
      || start <= now || gamePhase(game, game._liveState, now) !== "upcoming") continue;
    // The last 30 minutes keep the frozen pick: later prices rarely change it and did not pick better.
    const main = decisionFrozen(game, now) ? savedGamePick(game) : gamePicks(game.options, game.sport, game.starter_out)[0];
    if (!main || main.starterOut === "against" || main.probability < (main.starterOut === "with" && game.league === "KBL" ? NEWS_FLOOR : PAIR_FLOOR)) continue;
    const offer = markets?.[String(game.round)]?.[String(main.option.게임번호)];
    const date = String(game.date).slice(0, 5), key = `${date}|${game.round}`;
    if (!days.has(key)) days.set(key, { key, date, dateText: game.date, round: game.round, rows: [] });
    days.get(key).rows.push({ ...main, game, start, event: teams(game),
      single: typeof offer?.single_eligible === "boolean" ? offer.single_eligible : null });
  }
  return [...days.values()].flatMap(({ rows, ...group }) => {
    const day = best(rows);
    if (!day) return [];
    const slots = [...new Set(rows.map((row) => row.start))].sort((a, b) => a - b)
      .flatMap((start) => {
        const pair = best(rows.filter((row) => row.start === start));
        return pair?.legs.length === 2 ? [{ start, pair, sameAsDay: pair.legs.every((leg) => day.legs.includes(leg)) }] : [];
      });
    return [{ ...group, first: Math.min(...rows.map((row) => row.start)), day, slots }];
  }).sort((a, b) => a.first - b.first || Number(a.round) - Number(b.round));
}
