import test from "node:test";
import assert from "node:assert/strict";
import { pairPicks } from "./pair-picks.js";

const NOW = Date.parse("2099-09-06T00:00:00Z");
const game = (no, home, prices, extra = {}) => ({ year: 2099, date: "09.06(일) 16:00", round: 1, status: "경기전", sport: "bk", league: "KBL",
  home, away: `${home}상대`, options: ["홈", "원정"].map((선택, i) => ({ 게임번호: no, market: "승패", label: "", line: null, n_way: 2,
    선택, 배당: prices[i], selection_id: `s${no}${i}`, offer_id: `o${no}${i}` })), ...extra });
const homes = (pair) => pair.legs.map((leg) => leg.game.home);
const games = [game("0001", "가", [1.5, 2.2]), game("0002", "나", [1.6, 2.0]),
  game("0003", "다", [1.42, 2.4], { date: "09.06(일) 19:00" }), game("0004", "라", [1.7, 1.85], { date: "09.06(일) 19:00" })];

test("a day and each kickoff time get their two likeliest picks", () => {
  const [day, ...rest] = pairPicks(games, { 1: { "0003": { single_eligible: true }, "0001": { single_eligible: false } } }, NOW);
  assert.equal(rest.length, 0);
  assert.deepEqual(homes(day.day), ["다", "가"]);
  assert.deepEqual(day.day.legs.map((leg) => leg.single), [true, false]);
  assert.deepEqual(day.slots.map((slot) => homes(slot.pair)), [["가", "나"], ["다", "라"]]);
  assert.deepEqual(day.slots.map((slot) => slot.sameAsDay), [false, false]);
  const [a, b] = day.day.legs;
  assert.equal(day.day.odds, 2.13);
  assert.ok(Math.abs(day.day.both - a.probability * b.probability) < 1e-12);
  assert.ok(day.day.comboReturn < day.day.singleReturn && day.day.singleReturn < 0);
});
test("rounds are never mixed and one match never fills both legs", () => {
  assert.deepEqual(pairPicks([games[0], { ...games[1], round: 2 }], null, NOW), []);
  assert.deepEqual(pairPicks([games[0], { ...games[0] }], null, NOW), []);
});
test("frozen, started, repriced and overseas matches are left out", () => {
  const second = (extra) => pairPicks([games[0], { ...games[1], ...extra }], null, NOW);
  assert.equal(second({}).length, 1);
  assert.equal(second({}).at(0).day.legs[0].single, null);
  for (const extra of [{ league: "NBA" }, { _liveOddsChanged: true }, { _liveStarted: true }, { status: "배당대기" }]) assert.deepEqual(second(extra), []);
  assert.deepEqual(pairPicks(games.slice(0, 2), null, Date.parse("2099-09-06T06:30:00Z")), []);
});
test("the last half hour keeps the frozen picks instead of dropping them", () => {
  const frozen = games.slice(0, 2).map((row, i) => ({ ...row, game_pick_record: { prediction_snapshot_id: `d${i}`,
    kickoff: "2099-09-06T07:00:00Z", captured_at: "2099-09-06T05:00:00Z", pick: { version: "all-market-pick-v2", market: "승패", label: "",
      selection: "원정", odds: 1.5, probability: .6, game_no: `000${i + 1}`, selection_id: `s${i}`, offer_id: `o${i}` } } }));
  const [day] = pairPicks(frozen, null, Date.parse("2099-09-06T06:45:00Z"));
  assert.deepEqual(day.day.legs.map((leg) => leg.option.선택), ["원정", "원정"]);
  assert.deepEqual(pairPicks(frozen, null, Date.parse("2099-09-06T07:00:00Z")), []);
});
