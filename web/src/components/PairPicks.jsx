import { useState } from "react";
import { odds, pct, hhmm, dayTag } from "../lib/fmt.js";
import PickNotes from "./PickNotes.jsx";

const signed = (value) => (value < 0 ? "−" : "+") + Math.abs(value * 100).toFixed(1) + "%";

function Pair({ title, pair, isSelected, onSelect }) {
  const blocked = pair.legs.filter((leg) => leg.single === false), unknown = pair.legs.some((leg) => leg.single == null);
  return <section className="grid content-start gap-2 rounded-md border border-rule2 p-3" aria-label={title}>
    <h3 className="m-0 text-[14px] font-semibold">{title}</h3>
    {pair.legs.map(({ option, probability, starterOut, game, record }) => <div key={option.offer_id} className="grid gap-1"><div className="pick-line"><p className="tnum m-0">
      <b className="block text-[14px]">{game.home} vs {game.away}</b>
      <span className="block">{option.market}{option.label ? ` ${option.label}` : ""} · {option.선택} · {odds(option.배당)}배 · 적중확률 {pct(probability)}</span>
      <span className="block text-ink3">{game.league} · {game.date} · {Number(option.게임번호)}번</span></p>
      <button type="button" className="bet-record-button" disabled={isSelected(game, option)} onClick={() => onSelect(game, option)}
        aria-label={`${game.home} vs ${game.away} ${option.market} ${option.선택} 선택 목록에 담기`}>{isSelected(game, option) ? "✓ 담김" : "담기"}</button>
    </div><PickNotes game={game} pick={{ option, probability, starterOut }} frozen={Boolean(record)} /></div>)}
    {pair.legs.length === 2 ? <div className="tnum grid grid-cols-2 gap-2 border-t border-rule2 pt-2">
      <p className="m-0"><b>조합 {odds(pair.odds)}배</b>
        <span className="block">둘 다 적중 {pct(pair.both)}</span>
        <span className="block">예상 수익률 {signed(pair.comboReturn)}</span></p>
      <p className="m-0"><b>따로 사기</b>
        <span className="block">하나 이상 적중 {pct(pair.any)}</span>
        <span className="block">예상 수익률 {signed(pair.singleReturn)}</span></p>
    </div> : <p className="m-0 border-t border-rule2 pt-2">기준을 넘은 경기가 하나뿐입니다. 다른 경기를 억지로 묶지 않는 편이 낫습니다</p>}
    {(blocked.length > 0 || unknown) && <p className="m-0 text-ink3">{blocked.length > 0
      ? `${blocked.map((leg) => `${leg.game.home} vs ${leg.game.away}`).join(", ")} 경기는 한경기구매가 안 되어 따로 살 수 없습니다`
      : "한경기구매가 되는지 아직 확인되지 않았습니다"}</p>}
  </section>;
}

function Day({ group, ...props }) {
  const [start, setStart] = useState(null);
  const slots = group.slots.filter((slot) => !slot.sameAsDay), same = group.slots.filter((slot) => slot.sameAsDay);
  const time = (slot) => hhmm(slot.pair.legs[0].game.date);
  const slot = slots.find((row) => row.start === start);
  return <div className="grid gap-3">
    {slots.length > 0 && <div className="pair-switch" role="group" aria-label="시간대 선택">
      <button type="button" aria-pressed={!slot} onClick={() => setStart(null)}>하루 전체</button>
      {slots.map((row) => <button key={row.start} type="button" aria-pressed={slot === row} onClick={() => setStart(row.start)}>{time(row)} 시작</button>)}
    </div>}
    {slot ? <Pair title={`${time(slot)} 시작 경기만`} pair={slot.pair} {...props} />
      : <Pair title={`하루 전체 · ${group.round}회차${same.length ? ` · ${same.map(time).join(", ")} 시작 두 경기` : ""}`} pair={group.day} {...props} />}
  </div>;
}

export default function PairPicks({ groups, isSelected, onSelect }) {
  const today = groups?.[0] && dayTag(groups[0].dateText) === "오늘" ? groups[0] : null, first = today;
  const rest = (groups || []).slice(today ? 1 : 0), props = { isSelected, onSelect };
  const name = (group) => [dayTag(group.dateText), group.date].filter(Boolean).join(" ");
  return <section className="mb-3 grid gap-3 rounded-lg border border-signal bg-panel px-4 pt-4 pb-1 text-[13px]" aria-label="두 경기 추천">
    <h2 className="m-0 text-[16px] font-semibold">오늘의 두 경기 · 국내·아시아{first ? ` · ${name(first)}` : ""}</h2>
    {first ? <Day group={first} {...props} /> : <p className="m-0" role="status">{groups
      ? "오늘은 없음 · 기준을 넘은 국내·아시아 경기가 없습니다" : "최신 배당을 기다리고 있습니다"}</p>}
    {rest.length > 0 && <details><summary className="cursor-pointer font-semibold">다른 날짜와 회차 {rest.length}개 보기</summary>
      {rest.map((group) => <div key={group.key} className="mt-3 grid gap-2"><b>{name(group)}</b><Day group={group} {...props} /></div>)}</details>}
    <details className="pick-more"><summary>고르는 기준과 과거 성적</summary><p className="m-0 text-ink3">적중확률 75% 이상인 추천 픽만, 같은 회차에서 하루 두 경기까지 고릅니다. 상대 주전이 이번 경기부터 빠지면 먼저 고르고, KBL만 65%부터 넣습니다. 고른 팀의 주전이 빠지면 뺍니다. KBL 과거 119경기에서는 이런 픽이 78.2% 맞았고 배당 기준 예상은 65.0%였습니다. WKBL과 배구는 효과를 아직 확인하지 못해 75%를 그대로 씁니다. 아래 성적은 이 규칙을 넣기 전 기준입니다. 2024~2026년 자료로 다시 계산하면 한 경기씩은 78.9% 맞았고, 두 경기가 모두 맞은 날은 62.9%였습니다. 배당이 낮아 따로 사면 평균 약 10%, 조합은 약 18%를 잃었습니다. 열흘 가운데 사흘은 기준을 넘는 경기가 없습니다. 시작 30분 전부터는 픽을 바꾸지 않고, 배당이 달라지면 알려 드립니다</p></details>
  </section>;
}
