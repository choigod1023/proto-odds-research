import { useState } from 'react';
import { recommendationResults, RECOMMENDATION_SPORTS } from '../lib/recommendation-results.js';
import GameInfoModal from './GameInfoModal.jsx';
import RecommendationResultDetails from './RecommendationResultDetails.jsx';
import { SPORT_NAMES, accuracyTime } from '../lib/overall-accuracy.js';

export default function RecommendationResults({today,data,odds,now=Date.now()}) {
  const passes = today?.recommendation_performance?.passes;
  const [sport,setSport] = useState('all');
  const result = recommendationResults(today,data,odds,now,sport);
  const [opened,setOpened] = useState(null);
  const selected = result.settled.find(r=>r.id===opened);
  const date = r => accuracyTime(new Date(r.kickoff).toISOString());
  const sportName = r => SPORT_NAMES[r.sport] || SPORT_NAMES.unknown;
  const sports = [...new Set(result.settled.map(sportName))].map(name => {
    const rows = result.settled.filter(r => sportName(r) === name);
    return {name, total:rows.length, hit:rows.filter(r => r.outcome.state === 'hit').length};
  });
  return <section className="recommendation-results" aria-label="최근 추천 결과">
    <div className="recommendation-result-filters" role="group" aria-label="최근 추천 결과 종목 선택">
      {['all',...RECOMMENDATION_SPORTS,...(result.hasUnknownSport?['unknown']:[])].map(key =>
        <button type="button" key={key} aria-pressed={sport===key} onClick={()=>{setSport(key);setOpened(null);}}>
          {key==='all'?'전체':SPORT_NAMES[key]}
        </button>)}
    </div>
    <h2>{sport!=='all' && `${SPORT_NAMES[sport]} · `}{result.settled.length ? <>최근 추천 {result.settled.length}건 중 <strong>{result.hit}건 적중</strong></> : '추천 결과를 기다리고 있어요'}</h2>
    <p className="recommendation-result-scope">당시 추천 정책 기준 · 패스 제외</p>
    {passes?.captured > 0 && <p className="recommendation-result-rules">패스 별도 집계 · 전체 종목 사전 기록 {passes.captured}건 중 {passes.settled}건 정산 · 적중 {passes.hits} · 실패 {passes.misses} · 환불 {passes.refunds}</p>}
    <p className="recommendation-result-rules">최근 90일 사전 보존 기록 · 경기당 마지막 추천 한 건 · {sport==='all'?'전체 종목':'선택한 종목'}의 공식 결과 확정 경기 최대 10개 · 진행 중·무효 제외</p>
    {result.settled.length ? <>
      <ul className="recommendation-result-sports" aria-label="최근 추천 내 종목별 적중">
        {sports.map(s => <li key={s.name}>{s.name} · {s.total}건 중 {s.hit}건 적중</li>)}
      </ul>
      <p className="recommendation-result-rules">아래 최근 {result.settled.length}건만 집계한 성적입니다. 전체 적중률이나 인기 경기 순위가 아닙니다.</p>
      <div className="recommendation-result-columns" aria-hidden="true"><span>종목 · 리그</span><span>경기</span><span>경기 시각 · KST</span><span>결과</span></div>
      <div className="recommendation-result-tiles">
        {result.settled.map(r=><button type="button" key={r.id} className={`recommendation-result-tile is-${r.outcome.state}`}
          aria-haspopup="dialog" onClick={()=>setOpened(r.id)}
          aria-label={`${sportName(r)} ${date(r)} KST ${r.home} 대 ${r.away} ${r.outcome.state==='hit'?'적중':'실패'} 경기정보`}>
          <span className="recommendation-result-competition">{sportName(r)} · {r.league || '리그 정보 없음'}</span>
          <span className="recommendation-result-match">{r.home || '홈팀 정보 없음'} vs {r.away || '원정팀 정보 없음'}</span>
          <time dateTime={new Date(r.kickoff).toISOString()}>{date(r)} KST</time>
          <span className="recommendation-result-state"><b>{r.outcome.state==='hit'?'적중':'실패'}</b></span>
        </button>)}
      </div>
      <p className="recommendation-result-rules">최근 경기부터 표시 · 칸을 누르면 경기와 당시 추천을 확인할 수 있어요.</p>
    </> : <p>{sport!=='all' && '이 종목은 보존 기록에 공식 결과가 확정된 추천이 아직 없습니다. '}확인되지 않은 과거 추천은 넣지 않고, 새로 보존한 추천부터 결과를 쌓습니다.</p>}
    {(result.upcoming>0 || result.pending>0 || result.void>0) && <p className="recommendation-result-rules">경기 전 {result.upcoming}건 · 진행 중·결과 확인 중 {result.pending}건 · 무효 {result.void}건</p>}
    {selected && <GameInfoModal title={`${selected.home} vs ${selected.away}`} onClose={()=>setOpened(null)}>
      <RecommendationResultDetails entry={selected} />
    </GameInfoModal>}
  </section>;
}
