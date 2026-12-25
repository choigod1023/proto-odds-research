import test from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {createServer} from 'vite';
import {fileURLToPath} from 'node:url';

// 2026-12-16: odds-only market-baseline items are passes, never picks.
test('an unapproved item is shown as the game pick without a pass label or a recommendation button', async () => {
  const now = Date.now; Date.now = () => Date.parse('2099-09-06T00:00:00Z');
  const server = await createServer({configFile:false,root:fileURLToPath(new URL('../../',import.meta.url)),esbuild:{jsx:'automatic'},optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,watch:null,hmr:false},appType:'custom'});
  try {
    const {Game} = await server.ssrLoadModule('/src/pages/Markets.jsx');
    const options = ['언더','오버'].map((name,i)=>({게임번호:'2',market:'언더오버',label:'U 2.5',line:2.5,n_way:2,선택:name,배당:i?1.9:1.8,selection_id:`s${i}`,offer_id:`o${i}`,period:'full_game',settlement_scope:'full_including_extra:total_half'}));
    const pass = {selection_id:'s0',offer_id:'o0',market:'언더오버',label:'U 2.5',line:2.5,selection:'언더',odds:1.8,game_no:'2',
      settlement_rule:'total_half',model:'market-baseline-v1',automatic_recommendation:false,candidate_only:true,
      recommendation_status:'pass',pass_reason:'market_baseline_no_validated_edge'};
    const g = {year:2099,date:'09.06(일) 18:00',round:1,status:'경기전',sport:'bs',league:'리그',home:'홈팀',away:'원정팀',
      options,market_recommendations:{version:'multi-market-recommendations-v1',items:[pass]}};
    for (const detailOnly of [false, true]) {
      const html = renderToStaticMarkup(createElement(Game,{g,opts:options,wait:false,onSaveBet:()=>{},detailOnly}));
      assert.match(html, detailOnly ? /전 마켓 예측 픽/ : /추천 · 언더오버/);
      assert.match(html.replace(/<[^>]*>/g, ''), /언더오버 U 2\.5 ?·? ?언더/);
      assert.doesNotMatch(html, /패스/);
      assert.doesNotMatch(html, /이 추천을 선택 목록에 담기/);
    }
  } finally { Date.now = now; await server.close(); }
});

test('performance shows passes separately from recommendations', async () => {
  const server = await createServer({configFile:false,root:fileURLToPath(new URL('../../',import.meta.url)),esbuild:{jsx:'automatic'},optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,watch:null,hmr:false},appType:'custom'});
  try {
    const {MarketRecommendationPerformance, isPassRecommendation} = await server.ssrLoadModule('/src/components/MarketRecommendations.jsx');
    assert.equal(isPassRecommendation({recommendation_status:'pass'}), true);
    for (const model of ['market-baseline-v1','tipster-market-vote-v1','kleague1-team-poisson-handicap-v1',
      'kbl-team-margin-handicap-v1','unknown',null]) {
      assert.equal(isPassRecommendation({model,automatic_recommendation:true}), true);
      assert.equal(isPassRecommendation({model,recommendation_status:'pass'}, true), true);
    }
    assert.equal(isPassRecommendation({model:'market-baseline-v1'}, true), false);  // historical records stay picks
    const row = {captured:3,bets:3,hits:1,decided:3,refunds:0,roi:-0.4};
    const html = renderToStaticMarkup(createElement(MarketRecommendationPerformance,{data:{by_market:{}, passes:row}}));
    assert.match(html, /패스 · 참고 집계 · 정산 3건/);
  } finally { await server.close(); }
});
