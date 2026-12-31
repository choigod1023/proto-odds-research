import { odds, pct } from "../lib/fmt.js";

export default function PregameRecommendation({ recommendation }) {
  const {option, price, probability, estimatedRoi, frozen, result} = recommendation;
  const status = {hit: "적중", miss: "미적중", void: "무효"}[result] || "공식 결과 대기";
  return <span className="grid gap-1 rounded border border-rule bg-panel px-2 py-1" role="group" aria-label="경기별 1픽 기록">
    <small>{frozen ? `과거 1픽 · 사전 보존 · ${status}` : "경기별 1픽"}</small>
    <b>{option.market}{option.label ? ` ${option.label}` : ""} · {option.선택} · <span className="tnum">{odds(price)}배</span></b>
    <small>배당 기준 적중 가능성 {pct(probability)} · 추정 ROI {estimatedRoi > 0 ? "+" : ""}{pct(estimatedRoi)} · 무효 제외</small>
  </span>;
}

export function GamePickPerformance({ data }) {
  if (!data) return null;
  const percent = (value) => Number.isFinite(value) ? `${(100 * value).toFixed(1)}%` : "미산출";
  return <section className="my-3 text-[12px] leading-6" aria-label="전 마켓 예측 픽 성적">
    <b>전 마켓 예측 픽 성적</b>
    <p className="my-1">{data.settled ? `정산 ${data.settled}경기 · 적중률 ${percent(data.hit_rate)} (${data.hits}/${data.decided}) · 수익률 ${percent(data.roi)}` : "아직 정산된 기록이 없습니다"} · 대기 {data.pending}경기</p>
    {[["home", "국내와 아시아"], ["overseas", "해외"]].map(([key, label]) => {
      const row = data.regions?.[key];
      return row?.decided > 0 && <p key={key} className="tnum my-0">{label} · 적중률 {percent(row.hit_rate)} ({row.hits}/{row.decided}) · 배당 기준 예상 {percent(row.expected_hit_rate)} · 수익률 {percent(row.roi)}</p>;
    })}
    {Object.entries(data.starter_out?.leagues || {}).map(([league, row]) => row.decided > 0 && <p key={league} className="tnum my-0">상대 주전 첫 결장 · {league} · 적중률 {percent(row.hit_rate)} ({row.hits}/{row.decided}) · 배당 기준 예상 {percent(row.expected_hit_rate)} · 수익률 {percent(row.roi)}</p>)}
    {data.regions && data.settled > 0 && data.settled < 300 && <p className="my-1 text-ink3">경기 수가 적으면 하루 결과로도 크게 바뀝니다. 예상 적중률과 함께 보세요.</p>}
  </section>;
}

export function FeaturedPickPerformance({ data }) {
  if (!data) return null;
  const percent = (value) => Number.isFinite(value) ? `${(100 * value).toFixed(2)}%` : "미산출";
  return <section className="my-3 text-[12px] leading-6" aria-label="경기별 1픽 성적">
    <b>경기별 1픽 성적</b>
    <p className="my-1">기록 {data.captured}경기 · 정산 {data.settled}경기 · 대기 {data.pending}경기 · 무효 {data.refunds}경기</p>
    <p className="my-1">적중률 {percent(data.hit_rate)} ({data.hits}/{data.decided}) · 실현 ROI {percent(data.roi)}</p>
    {data.passes?.captured > 0 && <p className="my-1 text-ink3">패스 · 기록 {data.passes.captured}경기 · 정산 {data.passes.settled}경기 · ROI {percent(data.passes.roi)}</p>}
    <p className="my-1 text-ink3">사전 원장 도입 이후 경기당 1픽 · 공식 프로토 결과 · 가상 1단위 기준</p>
  </section>;
}
