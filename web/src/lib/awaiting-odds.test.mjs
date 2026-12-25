import test from "node:test";
import assert from "node:assert/strict";
import { awaitingOdds } from "./awaiting-odds.js";

test("domestic fixtures without a proto price are listed once and priced ones are not", () => {
  const row = (league, start, home, extra = {}) => ({ sport: "bk", league, md: "12.26", start, home, away: "원정", ...extra });
  const games = { a: row("KBL", "2026-12-26T16:30:00+09:00", "수원 KT"), b: row("KBL", "2026-12-26T14:00:00+09:00", "원주 DB"),
    c: row("KBL", "2026-12-26T14:00:00+09:00", "원주 DB"), d: row("NBA", "2026-12-26T14:00:00+09:00", "덴버"),
    e: row("WKBL", "2026-12-26T14:00:00+09:00", "KB스타즈", { cancelled: true }),
    f: row("KBL", "2026-12-27T14:00:00+09:00", "창원 LG", { md: "12.27" }), g: row("WKBL", "2026-12-26T09:00:00+09:00", "BNK 썸") };
  const now = Date.parse("2026-12-26T10:00:00+09:00");
  assert.deepEqual(awaitingOdds(games, [], "12.26", now).map((g) => `${g.time} ${g.home}`), ["14:00 원주 DB", "16:30 수원 KT"]);
  assert.deepEqual(awaitingOdds(Object.values(games), [{ league: "KBL", date: "12.26(토) 14:00" }], "12.26", now).map((g) => g.home), ["수원 KT"]);
  assert.deepEqual(awaitingOdds(games, [], "12.26", now, "vl"), []);
  assert.deepEqual(awaitingOdds(undefined, undefined, "12.26", now), []);
});
