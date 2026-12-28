import test from "node:test";
import assert from "node:assert/strict";
import { gamePicks, lateChange, livePick, savedGamePick, tipsterStance } from "./game-pick.js";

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
test("no sport skips a likelier side because it pays little", () => {
  for (const sport of ["bk", "vl"]) assert.equal(names(gamePicks(options, sport))[0], "승패 홈");
});
test("Shin gives the favourite more than the proportional split basketball keeps", () => {
  const [bk] = gamePicks(options, "bk"), [vl] = gamePicks(options, "vl");
  assert.ok(Math.abs(bk.probability - 3.2 / 4.4) < 1e-9);
  assert.equal(vl.probability, 0.760416667); // tests/test_game_pick.py pins the same value
});
test("a frozen pick only reports what moved", () => {
  const saved = { option: { ...options[2] }, probability: .51 };
  assert.equal(lateChange(saved, options, "bk").next.option.market, "승패");
  const pair = options.slice(2, 4), at = (home, away, label = "H -5.5") => pair.map((row, i) => ({ ...row, label, 배당: [home, away][i] }));
  assert.equal(lateChange(saved, pair, "bk"), null);
  assert.equal(lateChange(saved, at(1.72, 1.76), "bk"), null);
  const drop = lateChange(saved, at(1.55, 1.98), "bk");
  assert.deepEqual([drop.moved, drop.line, drop.next], [true, null, null]);
  assert.equal(lateChange(saved, at(1.9, 1.6), "bk").next.option.선택, "핸디원정");
  assert.equal(lateChange(saved, at(1.7, 1.78, "H -7.5"), "bk").line, "H -7.5");
  assert.equal(lateChange(saved, [], "bk"), null);
  assert.equal(lateChange(null, pair, "bk"), null);
});
test("before the start the pick follows a clear lead at today's prices", () => {
  const pair = options.slice(0, 2), saved = { option: { ...pair[0], 배당: 1.7 }, probability: .55 };
  const at = (home, away, more = []) => [...pair.map((row, i) => ({ ...row, 배당: [home, away][i] })), ...more];
  assert.equal(livePick(saved, at(1.7, 2.05), "bk"), null);
  assert.equal(livePick(saved, at(1.88, 1.85), "bk"), null); // under one point ahead
  assert.equal(livePick(saved, at(1.9, 1.8), "bk").option.선택, "원정");
  const total = (over) => rows("3", "언더오버", "U 160.5", 160.5, ["언더", "오버"], [2.4, over], "full:total_half");
  assert.equal(livePick(saved, at(1.7, 2.05, total(1.45)), "bk").option.선택, "오버");
  assert.equal(livePick(saved, at(1.7, 2.05, total(1.98)), "bk"), null);
});
test("a moved line replaces the saved pick and missing prices keep it", () => {
  const pair = options.slice(2, 4), saved = { option: { ...pair[0] }, probability: .51 };
  const moved = pair.map((row) => ({ ...row, label: "H -7.5", line: -7.5 }));
  assert.equal(livePick(saved, moved, "bk").option.label, "H -7.5");
  assert.equal(livePick(saved, options.slice(0, 2), "bk"), null); // the saved product is gone
  assert.equal(livePick(saved, [], "bk"), null);
  assert.equal(livePick(null, pair, "bk"), null);
});
test("the outside source is compared on the same product and line only", () => {
  const side = (selection, line = -5.5, market = "핸디캡") => ({ sides: [{ market, selection, line }] });
  assert.equal(tipsterStance(side("핸디홈"), options[2]), "agree");
  assert.equal(tipsterStance(side("핸디원정"), options[2]), "oppose");
  assert.equal(tipsterStance(side("핸디홈", -4.5), options[2]), null);
  assert.equal(tipsterStance(side("홈", null, "승패"), options[2]), null);
  assert.equal(tipsterStance(side("홈", null, "승패"), options[0]), "agree");
  assert.equal(tipsterStance(undefined, options[0]), null);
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
  const versioned = (version) => ({ ...game, game_pick_record: { ...game.game_pick_record, pick: { ...game.game_pick_record.pick, version } } });
  assert.ok(savedGamePick(versioned("all-market-pick-v2")));
  assert.equal(savedGamePick(versioned("other")), null);
  assert.equal(savedGamePick({ ...game, game_pick_record: { ...game.game_pick_record, captured_at: "2099-09-06T08:31:00Z" } }), null);
  assert.equal(savedGamePick({ ...game, game_pick_record: { ...game.game_pick_record, kickoff: "2099-09-07T09:00:00Z" } }), null);
});
