import { shinProbabilities } from "./live-odds.js";
import { scheduledAt } from "./match-status.js";

// Mirror of src/game_pick.py: every market's likeliest side, best one first.
export const GAME_PICK_VERSIONS = ["all-market-pick-v1", "all-market-pick-v2"];
const NAMES = {
  "승패|2": ["홈", "원정"], "승무패|3": ["홈", "무", "원정"], "언더오버|2": ["언더", "오버"],
  "핸디캡|2": ["핸디홈", "핸디원정"], "핸디캡|3": ["핸디홈", "핸디무", "핸디원정"],
};

// Basketball keeps the proportional split, which had the lower log loss there.
function fairProbability(prices, index, sport) {
  const p = sport === "bk" ? 1 / (prices[index] * prices.reduce((sum, value) => sum + 1 / value, 0))
    : shinProbabilities(prices)[index];
  return Math.round(p * 1e9) / 1e9;
}

const TEAM_MARKETS = new Set(["승패", "승무패", "핸디캡"]);
const TEAM_SIDES = { 홈: "home", 핸디홈: "home", 원정: "away", 핸디원정: "away" };

export function gamePicks(options, sport, news = null) {
  const groups = new Map();
  for (const row of options || []) {
    const number = String(row?.게임번호 ?? "");
    if (!groups.has(number)) groups.set(number, []);
    groups.get(number).push(row);
  }
  const ranked = [];
  for (const [number, rows] of groups) {
    const { market, n_way, line = null, settlement_scope: scope } = rows[0];
    const label = rows[0].label || "";
    const winner = ["승패", "승무패"].includes(market);
    if (winner ? label : rows[0].period !== "full_game" || !String(scope || "").includes(":")
      || !Number.isFinite(line)) continue;
    const names = NAMES[`${market}|${n_way}`];
    const prices = rows.map((row) => row.배당);
    if (!/^\d+$/.test(number) || !names || rows.length !== names.length
      || !names.every((name) => rows.some((row) => row.선택 === name))
      || rows.some((row) => row.market !== market || (row.label || "") !== label || (row.line ?? null) !== line
        || (row.settlement_scope || "") !== (scope || ""))
      || prices.some((price) => !Number.isFinite(price) || price <= 1)) continue;
    const price = Math.min(...prices);
    const option = rows[prices.indexOf(price)];
    if (prices.filter((value) => value === price).length !== 1 || !option.selection_id || !option.offer_id) continue;
    ranked.push({ option, probability: fairProbability(prices, prices.indexOf(price), sport) });
  }
  ranked.sort((a, b) => b.probability - a.probability
    || a.option.배당 - b.option.배당 || (a.option.selection_id < b.option.selection_id ? -1 : 1));
  const favours = ["bk", "vl"].includes(sport) ? news?.favours : null;
  if (["home", "away"].includes(favours)) {
    // Volleyball is untested, so the news marks its pick without choosing another market.
    const candidate = sport === "bk" ? ranked.find((row) => TEAM_MARKETS.has(row.option.market)) : ranked[0];
    if (candidate && TEAM_SIDES[candidate.option.선택] === favours) {
      candidate.starterOut = "with";
      ranked.splice(ranked.indexOf(candidate), 1);
      ranked.unshift(candidate);
    } else if (ranked[0] && TEAM_MARKETS.has(ranked[0].option.market)) {
      ranked[0].starterOut = "against";
    }
  }
  // One line per market: the main pick, then the best remaining side of each other market.
  return ranked.filter((row, index) => ranked.findIndex((other) => other.option.market === row.option.market) === index);
}

/** After T-30 the recorded pick, not current prices, is what gets shown and graded. */
export function savedGamePick(game) {
  const record = game?.game_pick_record, pick = record?.pick;
  const start = scheduledAt(game), captured = Date.parse(record?.captured_at);
  if (!GAME_PICK_VERSIONS.includes(pick?.version) || !record.prediction_snapshot_id || !Number.isFinite(start)
    || Date.parse(record.kickoff) !== start || !(captured < start - 1800000) || !(pick.odds > 1)) return null;
  return { option: { market: pick.market, label: pick.label, line: pick.line, 선택: pick.selection, 배당: pick.odds,
    게임번호: pick.game_no, selection_id: pick.selection_id, offer_id: pick.offer_id, 시장확률: pick.probability },
    probability: pick.probability, ...(pick.starter_out ? { starterOut: pick.starter_out } : {}),
    record: { ...game.prediction_record, prediction_snapshot_id: record.prediction_snapshot_id,
      captured_at: record.captured_at, kickoff: record.kickoff, market: pick.market, label: pick.label,
      selection: pick.selection, selection_id: pick.selection_id, offer_id: pick.offer_id, odds: pick.odds,
      probability: pick.probability, result: record.result?.result || "pending" } };
}

const MOVED = 0.05;

/** What changed on the slip after the pick was frozen at T-30. The pick itself never moves. */
export function lateChange(saved, latest, sport) {
  if (!saved || !latest?.length) return null;
  const { option } = saved;
  const now = latest.find((row) => String(row.게임번호) === String(option.게임번호) && row.market === option.market
    && row.선택 === option.선택);
  if (!now) return null;
  const next = gamePicks(latest, sport)[0];
  const change = {
    from: option.배당, to: now.배당,
    moved: Math.abs(now.배당 / option.배당 - 1) >= MOVED,
    line: (now.label || "") !== (option.label || "") ? now.label || "" : null,
    next: next && (next.option.market !== option.market || next.option.선택 !== option.선택) ? next : null,
  };
  return change.moved || change.line !== null || change.next ? change : null;
}

const SWITCH = 0.01;

/**
 * The pick to show between T-30 and the start when prices no longer favour the saved one, else null.
 * A lead under one point is ignored so near-even picks do not flip back and forth. Grading keeps the saved pick.
 */
export function livePick(saved, latest, sport, news = null) {
  if (!saved || !latest?.length) return null;
  const { option } = saved;
  const rows = latest.filter((row) => String(row.게임번호) === String(option.게임번호) && row.market === option.market);
  const index = rows.findIndex((row) => row.선택 === option.선택);
  const next = gamePicks(latest, sport, news)[0];
  if (!next) return null;
  const samePick = next.option.market === option.market && next.option.선택 === option.선택
    && (next.option.label || "") === (option.label || "");
  if (sport === "bk" && next.starterOut === "with" && !samePick) return next;
  if (index < 0) return null;
  // The saved line is off sale once it moves, so today's best pick replaces it.
  if ((rows[index].label || "") !== (option.label || "")) return next;
  if (samePick) return null;
  const prices = rows.map((row) => row.배당);
  if (prices.some((price) => !Number.isFinite(price) || price <= 1)) return null;
  return next.probability - fairProbability(prices, index, sport) >= SWITCH - 1e-9 ? next : null;
}

/** Whether the outside source backs our pick on the same product. Mirror of futurepick_previews.agreement. */
export function tipsterStance(outside, option) {
  const sides = new Set((outside?.sides || []).filter((side) => side.market === option?.market
    && (side.line == null || side.line === option.line)).map((side) => side.selection));
  return sides.size !== 1 ? null : sides.has(option.선택) ? "agree" : "oppose";
}
