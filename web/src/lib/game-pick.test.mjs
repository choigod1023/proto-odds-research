import test from "node:test";
import assert from "node:assert/strict";
import { gamePicks, savedGamePick } from "./game-pick.js";

const rows = (no, market, label, line, names, prices, scope) => names.map((선택, i) => ({ 게임번호: no, market, label, line,
  n_way: names.length, 선택, 배당: prices[i], selection_id: `s${no}${i}`, offer_id: `o${no}${i}`,
  ...(scope ? { period: "full_game", settlement_scope: scope } : {}) }));
const options = [
  ...rows("1", "승패", "", null, ["홈", "원정"], [1.2, 3.2]),
  ...rows("2", "핸디캡", "H -5.5", -5.5, ["핸디홈", "핸디원정"], [1.7, 1.78], "full:handicap_half"),
  ...rows("3", "언더오버", "U 160.5", 160.5, ["언더", "오버"], [1.76, 1.72], "full:total_half"),
  ...rows("4", "홀짝", "", null, ["홀", "짝"], [1.1, 5]),
];
const names = (list) => list.map((row) => `${row.option.market} ${row.option.선택}`);

test("the likeliest side of any market leads and every other market follows", () => {
  assert.deepEqual(names(gamePicks(options, "bs")), ["승패 홈", "핸디캡 핸디홈", "언더오버 오버"]);
});
test("basketball and volleyball start from 1.4, unless nothing pays that much", () => {
  for (const sport of ["bk", "vl"]) assert.deepEqual(names(gamePicks(options, sport)), ["핸디캡 핸디홈", "언더오버 오버", "승패 홈"]);
  assert.deepEqual(names(gamePicks(options.slice(0, 2), "bk")), ["승패 홈"]);
});
test("unsettleable, tied or incomplete products are never picked", () => {
  assert.deepEqual(gamePicks(rows("5", "언더오버", "U 2.5", 2.5, ["언더", "오버"], [1.5, 2.3]), "sc"), []);
  assert.deepEqual(gamePicks(rows("6", "승패", "", null, ["홈", "원정"], [1.75, 1.75]), "bk"), []);
  assert.deepEqual(gamePicks(options.slice(0, 1), "bk"), []);
  assert.deepEqual(gamePicks(undefined, "bk"), []);
});
test("a late or mismatched record is not a pregame pick", () => {
  const game = { year: 2099, date: "09.06(일) 18:00", game_pick_record: { prediction_snapshot_id: "d", kickoff: "2099-09-06T09:00:00Z",
    captured_at: "2099-09-06T08:00:00Z", pick: { version: "all-market-pick-v1", odds: 1.7, market: "핸디캡", selection: "핸디홈" } } };
  assert.equal(savedGamePick(game).record.result, "pending");
  assert.equal(savedGamePick({ ...game, game_pick_record: { ...game.game_pick_record, captured_at: "2099-09-06T08:31:00Z" } }), null);
  assert.equal(savedGamePick({ ...game, game_pick_record: { ...game.game_pick_record, kickoff: "2099-09-07T09:00:00Z" } }), null);
});
