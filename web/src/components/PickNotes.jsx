import { odds, pct } from "../lib/fmt.js";
import { lateChange, tipsterStance } from "../lib/game-pick.js";

const STANCE = { agree: "우리 픽과 같음", oppose: "우리 픽과 반대" };

/** "MM.DD HH:mm" stamps carry no year, so January follows December. */
const isLater = (a, b) => Math.abs(parseInt(a, 10) - parseInt(b, 10)) > 6 ? a < b : a > b;

/** The frozen pick against the price now, reported absences, and where the outside source stands. Links only outside a button. */
export default function PickNotes({ game, pick, frozen = false, links = false }) {
  if (!pick) return null;
  const late = frozen ? lateChange(pick, game._lateOptions, game.sport) : null;
  const absences = game.absences || [];
  // One line per page, stamped with its latest update.
  const sources = Object.values(absences.reduce((all, row) => (!all[row.url] || isLater(row.at, all[row.url].at) ? { ...all, [row.url]: row } : all), {}));
  const stance = tipsterStance(game.outside_picks, pick.option);
  if (!late && !game.outside_picks && !absences.length) return null;
  return <span className="grid gap-1 text-[12px]">
    {late && <span className="rounded border border-amber-400 bg-amber-50 px-2 py-1 text-amber-950" role="status">
      <b>픽을 정한 뒤 배당이 바뀌었습니다</b>
      {late.moved && <span className="tnum block">{pick.option.선택} {odds(late.from)}배 → {odds(late.to)}배</span>}
      {late.line !== null && <span className="block">기준점 {pick.option.label || "없음"} → {late.line || "없음"}</span>}
      {late.next && <span className="block">지금 배당으로는 {late.next.option.market}{late.next.option.label ? ` ${late.next.option.label}` : ""} {late.next.option.선택} · {odds(late.next.option.배당)}배 · 적중확률 {pct(late.next.probability)}</span>}
      <span className="block">아직 사지 않으셨다면 결장 소식을 확인하세요</span>
    </span>}
    {absences.length > 0 && <span className="text-ink2">
      <b>결장 보도</b> (참고용 · 추천 계산에 쓰지 않음)
      {[...new Set(absences.map((row) => row.team))].map((team) => <span key={team} className="block">{team}: {absences
        .filter((row) => row.team === team).map((row) => row.status === "출전 불투명" ? `${row.player}(불투명)` : row.player).join(", ")}</span>)}
      <span className="tnum block text-ink3">출처 {sources.map((row, i) => <span key={row.url}>{i > 0 && ", "}{links
        ? <a href={row.url} target="_blank" rel="noopener noreferrer" className="underline">{row.publisher}</a> : row.publisher} {row.at}</span>)}</span>
    </span>}
    {game.outside_picks && <span className="text-ink3">외부 픽 · {game.outside_picks.publisher}: {game.outside_picks.picks.join(", ")}{stance ? ` · ${STANCE[stance]}` : ""} (참고용 · 추천 계산에 쓰지 않음)</span>}
  </span>;
}
