import { scheduledAt } from "./match-status.js";

// Mirror of src/game_pick.py: every market's likeliest side, best one first.
export const GAME_PICK_VERSION = "all-market-pick-v1";
const MIN_ODDS = { bk: 1.4, vl: 1.4 };
const NAMES = {
  "승패|2": ["홈", "원정"], "승무패|3": ["홈", "무", "원정"], "언더오버|2": ["언더", "오버"],
  "핸디캡|2": ["핸디홈", "핸디원정"], "핸디캡|3": ["핸디홈", "핸디무", "핸디원정"],
};

export function gamePicks(options, sport) {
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
    ranked.push({ option, probability: 1 / (price * prices.reduce((sum, value) => sum + 1 / value, 0)) });
  }
  const floor = MIN_ODDS[sport] ?? 1;
  ranked.sort((a, b) => (a.option.배당 < floor) - (b.option.배당 < floor) || b.probability - a.probability
    || a.option.배당 - b.option.배당 || (a.option.selection_id < b.option.selection_id ? -1 : 1));
  // One line per market: the main pick, then the best remaining side of each other market.
  return ranked.filter((row, index) => ranked.findIndex((other) => other.option.market === row.option.market) === index);
}

/** After T-30 the recorded pick, not current prices, is what gets shown and graded. */
export function savedGamePick(game) {
  const record = game?.game_pick_record, pick = record?.pick;
  const start = scheduledAt(game), captured = Date.parse(record?.captured_at);
  if (pick?.version !== GAME_PICK_VERSION || !record.prediction_snapshot_id || !Number.isFinite(start)
    || Date.parse(record.kickoff) !== start || !(captured < start - 1800000) || !(pick.odds > 1)) return null;
  return { option: { market: pick.market, label: pick.label, line: pick.line, 선택: pick.selection, 배당: pick.odds,
    게임번호: pick.game_no, selection_id: pick.selection_id, offer_id: pick.offer_id, 시장확률: pick.probability },
    probability: pick.probability,
    record: { ...game.prediction_record, prediction_snapshot_id: record.prediction_snapshot_id,
      captured_at: record.captured_at, kickoff: record.kickoff, market: pick.market, label: pick.label,
      selection: pick.selection, selection_id: pick.selection_id, offer_id: pick.offer_id, odds: pick.odds,
      probability: pick.probability, result: record.result?.result || "pending" } };
}
