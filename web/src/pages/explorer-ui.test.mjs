import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

test("explorer groups by sport and league and renders only the first league without pagination", async () => {
  const originalNow = Date.now;
  Date.now = () => Date.parse("2099-09-06T00:00:00Z");
  const server = await createServer({ configFile: false,
    root: fileURLToPath(new URL("../../", import.meta.url)),
    esbuild: { jsx: "automatic" }, optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, watch: null, hmr: false }, appType: "custom" });
  try {
    const { GameList, Game, Choice, MarketCandidates, currentLossChoice, currentMarketCandidates } = await server.ssrLoadModule("/src/pages/Markets.jsx");
    const base = { year: 2099, date: "09.06(일) 18:00", round: 1, status: "경기전", options: [], sport: "bs" };
    const games = Array.from({ length: 40 }, (_, index) => ({ ...base,
      league: index < 2 ? "A리그" : "B리그", home: `홈${index}`, away: `원정${index}` }));
    const html = renderToStaticMarkup(createElement(GameList, { data: { live: games, past: [], year: 2099 } }));
    assert.match(html, /2개 리그 · 40경기/);
    assert.equal((html.match(/class="league-heading"/g) || []).length, 2);
    assert.equal((html.match(/class="match-row game-info-trigger"/g) || []).length, 2);
    assert.match(html, /aria-expanded="true"/);
    assert.match(html, /aria-expanded="false"/);
    assert.doesNotMatch(html, /경기 목록 페이지|pagination/);
    assert.ok(html.indexOf("종목 필터") < html.indexOf("리그별 경기"));
    assert.match(html, /덜 잃는 선택만 보기/);
    assert.doesNotMatch(html, /추천만 보기/);
    assert.match(html, /덜 잃는 선택 · 패스/);
    assert.match(html, /적중 우선 · 패스/);
    for (const title of ["핸디캡", "언더오버", "도전 픽"]) assert.ok(html.includes(`${title} · 패스`), title);
    const pick = { ...games[0], game_no: 7, market: "승패", sel: "홈", odds: 1.2,
      single_eligible: true, historical_roi: -.065, kickoff_at: "2099-09-06T09:00:00Z" };
    const choice = { picks: [pick], legs: 1, actual_odds: 1.2, historical_expected_roi: -.065 };
    const fixture = { ...games[0], options: [{ 게임번호: 7, market: "승패", 선택: "홈", 배당: 1.2 }] };
    assert.equal(currentLossChoice(choice, [fixture], Date.now()), choice);
    assert.equal(currentLossChoice(choice, [fixture], Date.parse(pick.kickoff_at)), null);
    assert.equal(currentLossChoice(choice, [{...fixture, _liveOddsChanged: true}], Date.now()), null);
    assert.equal(currentLossChoice({...choice, legs: 2}, [fixture], Date.now()), null);
    const line = { ...pick, market: "핸디캡", market_label: "H -1.5", odds: 1.4, market_prob: .66 };
    const lineFixture = { ...games[0], options: [{ 게임번호: 7, market: "핸디캡", label: "H -1.5", 선택: "홈", 배당: 1.4 }] };
    const kept = currentMarketCandidates([line, { ...line, odds: 1.5 }], [lineFixture], Date.now());
    assert.deepEqual(kept, [line]);
    assert.deepEqual(currentMarketCandidates([line], [lineFixture], Date.parse(line.kickoff_at)), []);
    assert.deepEqual(currentMarketCandidates(undefined, [lineFixture], Date.now()), []);
    const list = renderToStaticMarkup(createElement(MarketCandidates, { rows: kept }));
    assert.match(list, /전 마켓 후보 1개 · 핸디캡 1/);
    assert.match(list, /적중 66\.0%/);
    const card = renderToStaticMarkup(createElement(Choice, { title: "적중 우선", note: "설명", choice: { ...choice, market_hit_prob: .81 } }));
    assert.match(card, /적중 우선 · 한경기구매/);
    assert.match(card, /시장 기준 적중확률 81\.0%/);
    const openCard = renderToStaticMarkup(createElement(Choice, { title: "핸디캡", note: "설명", choice, pickState: () => "open", onSelect: () => {} }));
    assert.match(openCard, /<button(?![^>]*disabled)[^>]*>담기<\/button>/);
    const closedCard = renderToStaticMarkup(createElement(Choice, { title: "핸디캡", note: "설명", choice, pickState: () => "closed", onSelect: () => {} }));
    assert.match(closedCard, /<button[^>]*disabled=""[^>]*>마감<\/button>/);
    const why = renderToStaticMarkup(createElement(Choice, { title: "도전 픽", note: "설명", choice: null, reason: "합산 2.5배 이상이 없습니다" }));
    assert.match(why, /도전 픽 · 패스/);
    assert.match(why, /합산 2\.5배 이상이 없습니다/);
    const live = [{ ...fixture, event_key: "x" }];
    const fresh = new Date(Date.now()).toISOString();
    const page = renderToStaticMarkup(createElement(GameList, { data: { live, past: [], year: 2099, generated_at: fresh },
      today: { year: 2099, generated_at: fresh, source_generated_at: fresh, handicap_choice: choice,
        choice_reasons: { challenge_choice: "서버가 보낸 이유" } } }));
    assert.match(page, /핸디캡 · 한경기구매/);
    assert.match(page, /서버가 보낸 이유/);
    // 같은 경기가 두 회차에 발매되면 목록에 없는 회차의 선택도 보여 주고 담을 수 있어야 한다.
    const stampNow = new Date(Date.now()).toISOString();
    const listed = { year: 2099, date: "09.06(일) 18:00", round: 2, status: "경기전", sport: "vl", league: "KOVO여", home: "대전정관", away: "GS칼텍스",
      options: [{ 게임번호: "0150", market: "승패", n_way: 2, label: "", line: null, 선택: "홈", 배당: 2.3 }] };
    const source = { sport: "vl", league: "KOVO여", home: "대전정관", away: "GS칼텍스", date: listed.date, n_way: 2, label: "", result: "경기전" };
    const overlap = { ...listed, round: 1, game_no: "0163", market: "핸디캡", market_label: "H +1.5", sel: "핸디홈", odds: 1.61,
      match: "대전정관 vs GS칼텍스", single_eligible: true, historical_roi: -.12, market_prob: .56, kickoff_at: "2099-09-06T09:00:00Z" };
    const renderOverlap = (result, price = 1.61, live = listed) => renderToStaticMarkup(createElement(GameList, {
      data: { live: [live], past: [], year: 2099, generated_at: stampNow },
      marketOdds: { generated_at: stampNow, markets: { 1: { "0162": { ...source, game_no: "0162", market: "승패", odds: [2.3, 1.43], result },
        "0163": { ...source, game_no: "0163", market: "핸디캡", label: "H +1.5", odds: [price, 1.99], result } } } },
      today: { year: 2099, generated_at: stampNow, source_generated_at: stampNow, market_candidates: [overlap],
        handicap_choice: { legs: 1, picks: [overlap], actual_odds: 1.61, historical_expected_roi: -.12 } } }));
    const shown = renderOverlap("경기전");
    assert.match(shown, /핸디캡 · 한경기구매/);
    assert.match(shown, /전 마켓 후보 1개 · 핸디캡 1/);
    assert.match(shown, /<button(?![^>]*disabled)[^>]*>담기<\/button>/);
    for (const hidden of [renderOverlap("취소"), renderOverlap("경기전", 1.7), renderOverlap("경기전", 1.61, { ...listed, _liveStarted: true }),
      renderOverlap("경기전", 1.61, { ...listed, away: "다른 팀" })]) assert.match(hidden, /핸디캡 · 패스/);
    const record = { recorded: 3, settled: 2, pending: 1, hit_rate: .5, roi: -.285,
      recent: [{ day: "2099-09-05", result: "hit", profit: .43, picks: [{ ...pick, match: "홈0 vs 원정0", result: "hit" }] }] };
    const tracked = renderToStaticMarkup(createElement(Choice, { title: "적중 우선", note: "설명", choice: null, record }));
    assert.match(tracked, /2장 정산 · 적중률 50\.0% · 수익률 −28\.5%/);
    assert.match(tracked, /결과 대기 1장/);
    assert.match(tracked, /2099-09-05 · 적중 · \+43\.0%/);
    const empty = renderToStaticMarkup(createElement(Choice, { title: "적중 우선", note: "설명", choice: null, record: { recorded: 0, settled: 0, pending: 0, recent: [] } }));
    assert.match(empty, /아직 확정된 기록이 없습니다/);
    const row = renderToStaticMarkup(createElement(Game, { g: { ...games[0], form_home: { last10: "7승 3패" } }, opts: [], wait: false }));
    assert.match(row, /경기력/);
    assert.match(row, /7승 3패/);
    assert.match(row, /상세 근거/);
    const recommendationProps = { g: { ...games[0], form_home: { last10: "7승 3패" }, form_away: { last10: "4승 6패" } },
      opts: [], wait: false, highlightedToday: true,
      todayOption: { market: "승패", 선택: "홈", 배당: 1.8, 시장확률: .6 },
      todayMembership: { recommended: true, reason: "55% 기준을 통과했다", display: { text: "설정 55%" }, counterReason: "정책 통과" } };
    for (const detailOnly of [false, true]) {
      const rendered = renderToStaticMarkup(createElement(Game, { ...recommendationProps, detailOnly }));
      assert.match(rendered, /7승 3패/);
      assert.match(rendered, /4승 6패/);
      assert.doesNotMatch(rendered, /55%|정책 통과|사전 픽은 고정/);
    }
    const { Nav } = await server.ssrLoadModule("/src/components/ui.jsx");
    const nav = renderToStaticMarkup(createElement(Nav, { current: "markets.html" }));
    assert.equal((nav.match(/aria-label="화면 테마"/g) || []).length, 1);
    assert.match(nav, /테마 · 자동/);
    assert.match(nav, /내 기록/);
  } finally { await server.close(); Date.now = originalNow; }
});
