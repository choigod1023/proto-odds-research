import test from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

test("one qualifying match stands alone and a day without any says so", async () => {
  const server = await createServer({ configFile: false, root: fileURLToPath(new URL("../../", import.meta.url)),
    esbuild: { jsx: "automatic" }, optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, watch: null, hmr: false }, appType: "custom" });
  try {
    const { default: PairPicks } = await server.ssrLoadModule("/src/components/PairPicks.jsx");
    const kst = (days) => { const d = new Date(Date.now() + 9 * 3600000 + days * 86400000); return `${String(d.getUTCMonth() + 1).padStart(2, "0")}.${String(d.getUTCDate()).padStart(2, "0")}`; };
    const group = (days) => { const date = kst(days), game = { home: "가", away: "나", league: "KBL", sport: "bk", date: `${date}(일) 19:00` };
      return { key: date, date, dateText: game.date, round: 1, slots: [], day: { legs: [{ game, probability: .78, single: true,
        option: { 게임번호: "1", market: "승패", label: "", 선택: "홈", 배당: 1.15, offer_id: "o" } }] } }; };
    const show = (groups) => renderToStaticMarkup(createElement(PairPicks, { groups, isSelected: () => false, onSelect: () => {} })).replace(/<[^>]*>/g, " ");
    assert.match(show([group(0)]), /기준을 넘은 경기가 하나뿐입니다/);
    assert.doesNotMatch(show([group(0)]), /조합 \d|오늘은 없음 · 적중확률/);
    assert.match(show([]), /오늘은 없음/);
    assert.match(show([group(1)]), /오늘은 없음[\s\S]*다른 날짜와 회차\s+1\s*개 보기/);
    assert.match(show(null), /최신 배당을 기다리고/);
  } finally { await server.close(); }
});
