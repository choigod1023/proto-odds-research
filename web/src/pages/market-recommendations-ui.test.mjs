import test from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {createServer} from 'vite';
import {fileURLToPath} from 'node:url';

test('the pregame pick area includes winner, handicap and total in the card and detail',async()=>{
 const now=Date.now;Date.now=()=>Date.parse('2099-09-06T00:00:00Z');
 const server=await createServer({configFile:false,root:fileURLToPath(new URL('../../',import.meta.url)),esbuild:{jsx:'automatic'},optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,watch:null,hmr:false},appType:'custom'});
 try {
  const {Game}=await server.ssrLoadModule('/src/pages/Markets.jsx');
  const options=[
    ...['언더','오버'].map((name,i)=>({게임번호:'2',market:'언더오버',label:'U 2.5',line:2.5,n_way:2,선택:name,배당:i?1.9:1.8,selection_id:`s${i}`,offer_id:`o${i}`,period:'full_game',settlement_scope:'regulation:total_half'})),
    ...['핸디홈','핸디원정'].map((name,i)=>({게임번호:'3',market:'핸디캡',label:'H -1.5',line:-1.5,n_way:2,선택:name,배당:i?1.9:1.8,selection_id:`h${i}`,offer_id:`ho${i}`,period:'full_game',settlement_scope:'regulation:handicap_half'})),
  ];
  const winnerOptions=['홈','원정'].map((name,i)=>({게임번호:'1',market:'승패',n_way:2,선택:name,배당:i?1.7:2.1,시장확률:i?.55:.45,selection_id:`w${i}`,offer_id:`wo${i}`}));
  const item={selection_id:'s1',offer_id:'o1',market:'언더오버',label:'U 2.5',line:2.5,selection:'오버',odds:1.9,game_no:'2',settlement_rule:'regulation',model:'market-baseline-v1',automatic_recommendation:true};
  const handicap={...item,selection_id:'h0',offer_id:'ho0',market:'핸디캡',label:'H -1.5',line:-1.5,selection:'핸디홈',odds:1.8,game_no:'3'};
  const g={year:2099,date:'09.06(일) 18:00',round:1,status:'경기전',sport:'bs',league:'리그',home:'홈팀',away:'원정팀',options:[...options,...winnerOptions],market_recommendations:{version:'multi-market-recommendations-v1',items:[item,handicap]}};
  const featured = {prediction_snapshot_id:'snapshot',kickoff:'2099-09-06T09:00:00Z',
    captured_at:'2099-09-06T07:00:00Z',
    pick:{...handicap,version:'featured-pregame-v1',probability:.514,estimated_roi:-.075}};
  Object.assign(g,{prediction_revision_id:'snapshot',featured_pick_record:featured});
  const props={g,opts:g.options,wait:false,onSaveBet:()=>{},todayOption:winnerOptions[0]};
  for(const detailOnly of [false,true]){
    const html=renderToStaticMarkup(createElement(Game,{...props,detailOnly}));
    const pickArea = detailOnly
      ? html.split('aria-label="경기 예측"')[1].split('class="match-detail"')[0]
      : html.split('class="match-call-inline"')[1].split('<span class="flex flex-wrap items-start gap-1.5">')[0];
    // 대표 픽은 전 마켓에서 고르고, 나머지 마켓의 픽도 패스 없이 보여 준다.
    const text=pickArea.replace(/<[^>]*>/g,'');
    if(detailOnly) {
      assert.match(text,/전 마켓 예측 픽/);
      assert.match(text,/승패\s+·?\s*원정/);
    } else {
      // 목록에서는 대표 픽을 오른쪽 추천 칸에 한 번만 적는다.
      assert.doesNotMatch(text,/전 마켓 예측 픽|승패/);
      const row=html.replace(/<[^>]*>/g,' ').replace(/\s+/g,' ');
      assert.equal((row.match(/승패 원정/g)||[]).length,1);
      assert.match(row,/추천 · 승패 원정/);
    }
    assert.match(text,/언더오버 U 2\.5 · 언더 · 1\.80배 · 적중확률 51\.5%/);
    assert.match(text,/핸디캡 H -1\.5 · 핸디홈 · 1\.80배/);
    assert.doesNotMatch(text,/패스/);
    assert.doesNotMatch(html,/경기 추천 1픽|경기별 1픽 기록|이 추천을 선택 목록에 담기/);
    if(detailOnly) {
      assert.equal((pickArea.match(/>담기<\/button>/g)||[]).length,2);
      assert.match(html,/모델별 픽 비교/);
    } else {
      assert.doesNotMatch(html,/모델별 픽 비교/);
      assert.doesNotMatch(html,/title="경기 추천 1픽/);
    }
  }
  // 오른쪽 색 칸에는 마켓 이름과 함께 그 경기의 추천 픽이 나온다. 배당이 낮아도 가장 유력한 쪽을 고른다.
  const low=winnerOptions.map((o,i)=>({...o,배당:i?1.2:3.2}));
  const chip=renderToStaticMarkup(createElement(Game,{...props,g:{...g,sport:'bk',options:[...options,...low]}}))
    .split('title="이 경기의 추천 픽')[1].replace(/^[^>]*>/,'').replace(/<[^>]*>/g,' ').replace(/\s+/g,' ');
  assert.match(chip,/추천 · 승패 원정 1\.20배 적중 72\.7%/);
  const fallback = renderToStaticMarkup(createElement(Game,{...props,g:{...g,options:[],market_recommendations:null}}));
  assert.doesNotMatch(fallback,/경기 추천 1픽/);
  assert.match(fallback,/title="승패 · 홈 배당"[^>]*>.*?홈<\/span><span[^>]*>2\.10<\/span>/);
  const marketOnly=renderToStaticMarkup(createElement(Game,{...props,g:{...g,options},opts:options,todayOption:null,detailOnly:true}));
  assert.match(marketOnly,/전 마켓 예측 픽/);
  assert.doesNotMatch(marketOnly,/승패 계열 사전 픽 없음|패스/);
  const fixture=Object.fromEntries(['sport','league','home','away','year','round','date'].map(k=>[k,g[k]]));
  const record={prediction_snapshot_id:'snapshot',fixture,kickoff:'2099-09-06T09:00:00Z',captured_at:'2099-09-06T07:00:00Z',
    market_recommendations:{version:'multi-market-recommendations-v1',generated_at:'2099-09-06T06:59:00Z',items:[item]},
    market_recommendation_options:options,
    market_recommendation_results:[{result:'hit',selection_id:'s1',offer_id:'o1',market:'언더오버',line:2.5,settlement_rule:'regulation',odds:'1.9',net_units:'0.9'}]};
  Date.now=()=>Date.parse('2099-09-06T08:45:00Z');
  for(const detailOnly of [false,true]){
    const html=renderToStaticMarkup(createElement(Game,{...props,g:{...g,market_prediction_record:record,featured_pick_record:{...featured,result:{result:"hit"}}},detailOnly}));
    if(detailOnly) {
      assert.match(html,/보존된 경기 전 추천.*순손익 \+0\.90단위/);
    } else {
      assert.match(html,/보존된 시장별.*1\.90배.*적중/);
      assert.doesNotMatch(html,/2099-09-06T07:00:00Z|순손익/);
    }
    assert.doesNotMatch(html,/이 추천을 선택 목록에 담기/);
    assert.match(html,/과거 1픽 · 사전 보존 · 적중.*핸디캡 H -1\.5 · 핸디홈/);
  }
  const gamePick={prediction_snapshot_id:'snapshot',kickoff:'2099-09-06T09:00:00Z',captured_at:'2099-09-06T07:00:00Z',result:{result:'miss'},
    pick:{version:'all-market-pick-v1',market:'핸디캡',label:'H -1.5',line:-1.5,selection:'핸디홈',selection_id:'h0',offer_id:'ho0',odds:1.8,game_no:'3',probability:.514}};
  const graded=renderToStaticMarkup(createElement(Game,{...props,g:{...g,status:'정산',score:[1,0],game_pick_record:gamePick}})).replace(/<[^>]*>/g,'');
  assert.match(graded,/적중실패 · 핸디캡 H -1\.5 핸디홈/);
  assert.match(graded,/당시 배당 1\.80배/);
  // 시작 전에는 지금 배당을 따라 픽이 바뀌고, 시작했거나 배당 자료가 오래됐으면 30분 전 픽을 쓴다.
  const pending={...gamePick,result:undefined}, late=g.options.map(o=>o.게임번호==='3'?{...o,배당:o.선택==='핸디원정'?1.3:3.1}:o);
  const card=(time,changes={},extra={})=>{Date.now=()=>Date.parse(time);
    return renderToStaticMarkup(createElement(Game,{...props,...extra,g:{...g,game_pick_record:pending,_decisionFrozen:true,_lateOptions:late,_lateAt:'2099-09-06T08:44:00Z',...changes}}))
      .replace(/<[^>]*>/g,' ').replace(/\s+/g,' ');};
  for(const detailOnly of [false,true]){
    const swapped=card('2099-09-06T08:45:00Z',{},{detailOnly});
    assert.match(swapped,/배당이 바뀌어 픽을 바꿨습니다 30분 전: 핸디캡 H -1\.5 핸디홈 · 1\.80배 지금: 핸디캡 H -1\.5 핸디원정 · 1\.30배/);
    if(!detailOnly) assert.match(swapped,/추천 · 핸디캡 H -1\.5 핸디원정 1\.30배/);
  }
  assert.match(card('2099-09-06T08:45:00Z',{_lateAt:'2099-09-06T08:30:00Z'}),/추천 · 핸디캡 H -1\.5 핸디홈 1\.80배/);
  const started=card('2099-09-06T09:01:00Z',{_lateAt:'2099-09-06T09:00:30Z'});
  assert.match(started,/추천 · 핸디캡 H -1\.5 핸디홈 1\.80배/);
  assert.doesNotMatch(started,/픽을 바꿨습니다/);
  const passed = {...record, market_recommendations: {...record.market_recommendations,
    items:[{...item, recommendation_status:'pass', automatic_recommendation:false}]}};
  const passHtml = renderToStaticMarkup(createElement(Game,{...props,detailOnly:true,g:{...g,market_prediction_record:passed,
    featured_pick_record:{...featured,pick:{...featured.pick,recommendation_status:'pass'}}}}));
  assert.match(passHtml,/언더오버 U 2\.5 · 패스.*참고 결과 적중/);
  assert.doesNotMatch(passHtml,/보존된 경기 전 추천|과거 1픽|이 추천을 선택 목록에 담기/);
  const savedRender = (recordChanges, gameChanges={}) => renderToStaticMarkup(createElement(Game,{...props,detailOnly:true,g:{...g,...gameChanges,market_prediction_record:{...record,...recordChanges}}}));
  assert.match(savedRender({}, {options:[]}),/보존된 경기 전 추천/);
  assert.match(savedRender({fixture:undefined,market_recommendation_options:[]}),/보존된 경기 전 추천/);
  assert.doesNotMatch(savedRender({fixture:undefined}, {options:[]}),/보존된 경기 전 추천/);
  assert.doesNotMatch(savedRender({kickoff:'2099-09-07T09:00:00Z'}),/보존된 경기 전 추천/);
  const keyed = {o1:{result:'hit',market:'언더오버',line:2.5,odds:'1.9',net_units:'0.9'}};
  assert.match(savedRender({market_recommendation_results:keyed}),/순손익 \+0\.90단위/);
  assert.doesNotMatch(savedRender({prediction_snapshot_id:null}, {_decisionFrozen:true}),/보존된 경기 전 추천/);
  assert.match(savedRender({market_recommendation_results:{o1:{...keyed.o1,result:'miss',net_units:'-1'}}}),/미적중 · 순손익 -1\.00단위/);
  assert.match(savedRender({market_recommendation_results:{o1:{...keyed.o1,result:'void',net_units:'0'}}}),/무효 · 순손익 0\.00단위/);
  assert.match(savedRender({market_recommendation_results:{}}),/결과 대기/);
  assert.doesNotMatch(savedRender({fixture:{...fixture,home:'다른 팀'}}),/보존된 경기 전 추천/);
  assert.doesNotMatch(savedRender({market_recommendation_options:[]}, {options:options.map(o=>({...o,offer_id:'changed'}))}),/보존된 경기 전 추천/);
  assert.doesNotMatch(savedRender({captured_at:'2099-09-06T08:45:00Z'}),/보존된 경기 전 추천/);
  assert.doesNotMatch(savedRender({market_recommendation_results:[{...record.market_recommendation_results[0],offer_id:'other'}]}),/순손익/);
  assert.doesNotMatch(savedRender({market_recommendation_results:[{...record.market_recommendation_results[0],net_units:'900'}]}),/순손익/);
  Date.now=()=>Date.parse('2099-09-06T00:00:00Z');
  for(const extra of [{stale:true},{wait:true},{g:{...g,_liveOddsChanged:true}}]){
    const html=renderToStaticMarkup(createElement(Game,{...props,...extra}));assert.doesNotMatch(html,/경기 추천 1픽|언더오버 U 2\.5 · 오버|핸디캡 H -1\.5 · 핸디홈/);
  }
 } finally {Date.now=now;await server.close();}
});
