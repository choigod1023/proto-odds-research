import test from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

test("a frozen pick stays put while the note reports the new price and the outside source", async () => {
  const server = await createServer({ configFile: false, root: fileURLToPath(new URL("../../", import.meta.url)),
    esbuild: { jsx: "automatic" }, optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, watch: null, hmr: false }, appType: "custom" });
  try {
    const { default: PickNotes } = await server.ssrLoadModule("/src/components/PickNotes.jsx");
    const rows = (home, away) => ["홈", "원정"].map((선택, i) => ({ 게임번호: "1", market: "승패", label: "", line: null, n_way: 2,
      선택, 배당: [home, away][i], selection_id: `s${i}`, offer_id: `o${i}` }));
    const pick = { option: rows(1.5, 2.3)[0], probability: .61 };
    const show = (game, frozen = true) => renderToStaticMarkup(createElement(PickNotes, { game: { sport: "bk", ...game }, pick, frozen })).replace(/<[^>]*>/g, "");
    const flipped = show({ _lateOptions: rows(2.1, 1.6), outside_picks: { publisher: "퓨처픽", picks: ["가 승"], sides: [{ market: "승패", selection: "원정", line: null }] } });
    assert.match(flipped, /홈 1\.50배 → 2\.10배/);
    assert.match(flipped, /지금 배당으로는 승패 원정 · 1\.60배/);
    assert.match(flipped, /퓨처픽: 가 승 · 우리 픽과 반대/);
    const now = { option: rows(2.1, 1.6)[1], probability: .568 };
    const swapped = renderToStaticMarkup(createElement(PickNotes, { game: { sport: "bk", _lateOptions: rows(2.1, 1.6) }, pick: now, frozen: true, replaced: pick })).replace(/<[^>]*>/g, "");
    assert.match(swapped, /픽을 바꿨습니다30분 전: 승패 홈 · 1\.50배지금: 승패 원정 · 1\.60배 · 적중확률 56\.8%성적은 30분 전 픽/);
    assert.doesNotMatch(swapped, /픽을 정한 뒤 배당이/);
    const absent = { absences: [{ team: "서울SK", player: "김가상", publisher: "루키", url: "https://www.rookie.co.kr/news/articleView.html?idxno=1", at: "12.25 14:00" },
      { team: "서울SK", player: "박시험", status: "출전 불투명", publisher: "K-lineup", url: "https://klineup.com/kbl", at: "12.24 10:00" },
      { team: "서울삼성", player: "최견본", status: "결장", publisher: "K-lineup", url: "https://klineup.com/kbl", at: "12.25 09:00" }] };
    assert.match(show(absent), /결장 보도[\s\S]*서울SK: 김가상, 박시험\(불투명\)서울삼성: 최견본출처 루키 12\.25 14:00, K-lineup 12\.25 09:00/);
    assert.match(show({ absences: ["12.31 23:00", "01.01 10:00"].map((at) => ({ ...absent.absences[1], player: at, at })) }), /K-lineup 01\.01 10:00/);
    assert.match(show(absent), /참고용/);
    assert.match(show({ ...absent, league: "KBL" }), /주전의 첫 결장만 픽에 반영/);
    const news = (starterOut, extra = {}) => renderToStaticMarkup(createElement(PickNotes, { pick: { ...now, starterOut }, frozen: true,
      game: { sport: "bk", league: "KBL", starter_out: { favours: "away", out: [{ team: "서울SK", player: "김가상", minutes: 30 }] } }, ...extra })).replace(/<[^>]*>/g, "");
    assert.match(news("with"), /상대 주전이 이번 경기부터 빠집니다서울SK 김가상그래서 이 픽을 먼저/);
    assert.match(news("against"), /고른 팀의 주전이[\s\S]*오늘의 두 경기에서는 뺍니다/);
    assert.match(news("with", { replaced: pick }), /상대 주전 결장 소식으로 픽을 바꿨습니다30분 전/);
    const html = (links) => renderToStaticMarkup(createElement(PickNotes, { game: { sport: "bk", ...absent }, pick, links }));
    assert.match(html(true), /href="https:\/\/www\.rookie\.co\.kr/);
    assert.doesNotMatch(html(false), /<a /);
    assert.equal(show({ _lateOptions: rows(1.5, 2.3) }), "");
    assert.equal(show({ _lateOptions: rows(2.1, 1.6) }, false), "");
  } finally { await server.close(); }
});
