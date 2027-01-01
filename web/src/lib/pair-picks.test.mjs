import test from "node:test";
import assert from "node:assert/strict";
import { pairPicks } from "./pair-picks.js";

const NOW = Date.parse("2099-09-06T00:00:00Z");
const game = (no, home, prices, extra = {}) => ({ year: 2099, date: "09.06(일) 16:00", round: 1, status: "경기전", sport: "bk", league: "KBL",
  home, away: `${home}상대`, options: ["홈", "원정"].map((선택, i) => ({ 게임번호: no, market: "승패", label: "", line: null, n_way: 2,
    선택, 배당: prices[i], selection_id: `s${no}${i}`, offer_id: `o${no}${i}` })), ...extra });
const homes = (pair) => pair.legs.map((leg) => leg.game.home);
const games = [game("0001", "가", [1.14, 3.9]), game("0002", "나", [1.15, 3.8]),
  game("0003", "다", [1.1, 4.5], { date: "09.06(일) 19:00" }), game("0004", "라", [1.16, 3.75], { date: "09.06(일) 19:00" })];

test("a day and each kickoff time get their two likeliest picks", () => {
  const [day, ...rest] = pairPicks(games, { 1: { "0003": { single_eligible: true }, "0001": { single_eligible: false } } }, NOW);
  assert.equal(rest.length, 0);
  assert.deepEqual(homes(day.day), ["다", "가"]);
  assert.deepEqual(day.day.legs.map((leg) => leg.single), [true, false]);
  assert.deepEqual(day.slots.map((slot) => homes(slot.pair)), [["가", "나"], ["다", "라"]]);
  assert.deepEqual(day.slots.map((slot) => slot.sameAsDay), [false, false]);
  const [a, b] = day.day.legs;
  assert.equal(day.day.odds, 1.25);
  assert.ok(Math.abs(day.day.both - a.probability * b.probability) < 1e-12);
  assert.ok(day.day.comboReturn < day.day.singleReturn && day.day.singleReturn < 0);
});
test("rounds are never mixed and one match never fills both legs", () => {
  assert.deepEqual(pairPicks([games[0], { ...games[1], round: 2 }], null, NOW).map((row) => homes(row.day)), [["가"], ["나"]]);
  const [alone] = pairPicks([games[0], { ...games[0] }], null, NOW);
  assert.deepEqual([homes(alone.day), alone.slots], [["가"], []]);
});
test("a pick under 75% is never offered, even when nothing else is left", () => {
  const weak = game("0005", "마", [1.25, 2.95]); // 70.2%
  assert.deepEqual(pairPicks([weak], null, NOW), []);
  assert.deepEqual(homes(pairPicks([games[0], weak], null, NOW)[0].day), ["가"]);
});
test("frozen, started, repriced and overseas matches are left out", () => {
  const second = (extra) => pairPicks([games[0], { ...games[1], ...extra }], null, NOW);
  assert.equal(second({})[0].day.legs.length, 2);
  assert.equal(second({}).at(0).day.legs[0].single, null);
  for (const extra of [{ league: "NBA" }, { _liveOddsChanged: true }, { _liveStarted: true }, { status: "배당대기" }]) assert.deepEqual(homes(second(extra)[0].day), ["가"]);
  assert.deepEqual(pairPicks(games.slice(0, 2), null, Date.parse("2099-09-06T06:30:00Z")), []);
});
test("the last half hour keeps the frozen picks instead of dropping them", () => {
  const frozen = games.slice(0, 2).map((row, i) => ({ ...row, game_pick_record: { prediction_snapshot_id: `d${i}`,
    kickoff: "2099-09-06T07:00:00Z", captured_at: "2099-09-06T05:00:00Z", pick: { version: "all-market-pick-v2", market: "승패", label: "",
      selection: "원정", odds: 1.15, probability: .8, game_no: `000${i + 1}`, selection_id: `s${i}`, offer_id: `o${i}` } } }));
  const [day] = pairPicks(frozen, null, Date.parse("2099-09-06T06:45:00Z"));
  assert.deepEqual(day.day.legs.map((leg) => leg.option.선택), ["원정", "원정"]);
  assert.deepEqual(pairPicks(frozen, null, Date.parse("2099-09-06T07:00:00Z")), []);
});

test("a first absence on the other side opens the day's games from 65% and comes first", () => {
  const out = (favours) => ({ starter_out: { favours, out: [] } });
  const mid = game("0006", "바", [1.3, 2.7], out("home")); // 67.5%
  assert.deepEqual(homes(pairPicks([games[0], games[2], mid], null, NOW)[0].day), ["바", "다"]);
  assert.deepEqual(pairPicks([game("0006", "바", [1.3, 2.7])], null, NOW), []);
  assert.deepEqual(pairPicks([game("0007", "사", [1.4, 2.4], out("home"))], null, NOW), []); // 63.2%
  assert.deepEqual(homes(pairPicks([games[0], { ...games[2], ...out("away") }], null, NOW)[0].day), ["가"]);
});
test("WKBL news comes first but keeps the 75% floor, before and after the freeze", () => {
  const wkbl = (no, home, prices, extra) => game(no, home, prices, { league: "WKBL", starter_out: { favours: "home", out: [] }, ...extra });
  assert.deepEqual(homes(pairPicks([games[2], games[0], wkbl("0009", "자", [1.16, 3.75])], null, NOW)[0].day), ["자", "다"]);
  const mid = wkbl("0009", "자", [1.3, 2.7]); // 67.5%
  assert.deepEqual(pairPicks([mid], null, NOW), []);
  assert.deepEqual(homes(pairPicks([{ ...mid, league: "KBL" }], null, NOW)[0].day), ["자"]);
  const frozen = { ...mid, game_pick_record: { prediction_snapshot_id: "d", kickoff: "2099-09-06T07:00:00Z", captured_at: "2099-09-06T05:00:00Z",
    pick: { version: "all-market-pick-v2", market: "승패", label: "", selection: "홈", odds: 1.3, probability: .67, game_no: "0009",
      selection_id: "s", offer_id: "o", starter_out: "with" } } };
  assert.deepEqual(pairPicks([frozen], null, Date.parse("2099-09-06T06:40:00Z")), []);
});
test("the frozen pick keeps the news it was chosen with", () => {
  const frozen = (tag) => ({ ...games[0], game_pick_record: { prediction_snapshot_id: "d", kickoff: "2099-09-06T07:00:00Z",
    captured_at: "2099-09-06T05:00:00Z", pick: { version: "all-market-pick-v2", market: "승패", label: "", selection: "홈", odds: 1.3,
      probability: .67, game_no: "0001", selection_id: "s", offer_id: "o", ...(tag ? { starter_out: tag } : {}) } } });
  const at = Date.parse("2099-09-06T06:40:00Z");
  assert.equal(pairPicks([frozen("with")], null, at)[0].day.legs[0].starterOut, "with");
  assert.deepEqual(pairPicks([frozen(null)], null, at), []);
});
test("volleyball news changes the order but not the 75% floor", () => {
  const vl = (no, home, prices, favours) => game(no, home, prices, { sport: "vl", league: "KOVO남", ...(favours ? { starter_out: { favours, out: [] } } : {}) });
  assert.deepEqual(homes(pairPicks([games[2], games[0], vl("0008", "아", [1.16, 3.75], "home")], null, NOW)[0].day), ["아", "다"]);
  assert.deepEqual(pairPicks([vl("0008", "아", [1.3, 2.7], "home")], null, NOW), []);
});
