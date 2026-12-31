import { odds, pct } from "../lib/fmt.js";
import { lateChange, tipsterStance } from "../lib/game-pick.js";

/** Leagues where the server looks for a starter's first missed game (src/starter_out.py). */
const NEWS_LEAGUES = new Set(["KBL", "WKBL", "KOVO남", "KOVO여"]);
const STANCE = { agree: "우리 픽과 같음", oppose: "우리 픽과 반대" };

/** "MM.DD HH:mm" stamps carry no year, so January follows December. */
const isLater = (a, b) => Math.abs(parseInt(a, 10) - parseInt(b, 10)) > 6 ? a < b : a > b;

const name = ({ option }) => `${option.market}${option.label ? ` ${option.label}` : ""} ${option.선택} · ${odds(option.배당)}배`;

/** The T-30 pick against the price now, reported absences, and where the outside source stands. Links only outside a button.
 *  `replaced` is the T-30 pick when `pick` has taken its place. */
export default function PickNotes({ game, pick, frozen = false, links = false, replaced = null }) {
  if (!pick) return null;
  const late = frozen && !replaced ? lateChange(pick, game._lateOptions, game.sport) : null;
  const absences = game.absences || [];
  // One line per page, stamped with its latest update.
  const sources = Object.values(absences.reduce((all, row) => (!all[row.url] || isLater(row.at, all[row.url].at) ? { ...all, [row.url]: row } : all), {}));
  const stance = tipsterStance(game.outside_picks, pick.option);
  const starter = pick.starterOut, byNews = starter === "with" && replaced && replaced.starterOut !== "with";
  const out = (game.starter_out?.out || []).map((row) => `${row.team} ${row.player}`).join(", ");
  if (!late && !replaced && !starter && !game.outside_picks && !absences.length) return null;
  return <span className="grid gap-1 text-[12px]">
    {replaced && <span className="rounded border border-amber-400 bg-amber-50 px-2 py-1 text-amber-950" role="status">
      <b>{byNews ? "상대 주전 결장 소식으로 픽을 바꿨습니다" : "배당이 바뀌어 픽을 바꿨습니다"}</b>
      <span className="tnum block">30분 전: {name(replaced)}</span>
      <span className="tnum block">지금: {name(pick)} · 적중확률 {pct(pick.probability)}</span>
      <span className="block">성적은 30분 전 픽으로 기록합니다</span>
    </span>}
    {late && <span className="rounded border border-amber-400 bg-amber-50 px-2 py-1 text-amber-950" role="status">
      <b>픽을 정한 뒤 배당이 바뀌었습니다</b>
      {late.moved && <span className="tnum block">{pick.option.선택} {odds(late.from)}배 → {odds(late.to)}배</span>}
      {late.line !== null && <span className="block">기준점 {pick.option.label || "없음"} → {late.line || "없음"}</span>}
      {late.next && <span className="block">지금 배당으로는 {late.next.option.market}{late.next.option.label ? ` ${late.next.option.label}` : ""} {late.next.option.선택} · {odds(late.next.option.배당)}배 · 적중확률 {pct(late.next.probability)}</span>}
      <span className="block">아직 사지 않으셨다면 결장 소식을 확인하세요</span>
    </span>}
    {starter && <span className="rounded border border-rule2 px-2 py-1">
      <b>{starter === "with" ? "상대 주전이 이번 경기부터 빠집니다" : "고른 팀의 주전이 이번 경기부터 빠집니다"}</b>
      {out && <span className="block">{out}</span>}
      <span className="block text-ink3">{starter === "against" ? "그래서 오늘의 두 경기에서는 뺍니다"
        : game.sport === "bk" ? "그래서 이 픽을 먼저 골랐습니다. 적중확률은 배당 기준 그대로입니다"
          : "오늘의 두 경기에서 앞에 놓습니다. 배구는 효과를 아직 확인하지 못했습니다"}</span>
    </span>}
    {absences.length > 0 && <span className="text-ink2">
      <b>결장 보도</b> ({NEWS_LEAGUES.has(game.league) ? "주전의 첫 결장만 픽에 반영" : "참고용 · 추천 계산에 쓰지 않음"})
      {[...new Set(absences.map((row) => row.team))].map((team) => <span key={team} className="block">{team}: {absences
        .filter((row) => row.team === team).map((row) => row.status === "출전 불투명" ? `${row.player}(불투명)` : row.player).join(", ")}</span>)}
      <span className="tnum block text-ink3">출처 {sources.map((row, i) => <span key={row.url}>{i > 0 && ", "}{links
        ? <a href={row.url} target="_blank" rel="noopener noreferrer" className="underline">{row.publisher}</a> : row.publisher} {row.at}</span>)}</span>
    </span>}
    {game.outside_picks && <span className="text-ink3">외부 픽 · {game.outside_picks.publisher}: {game.outside_picks.picks.join(", ")}{stance ? ` · ${STANCE[stance]}` : ""} (참고용 · 추천 계산에 쓰지 않음)</span>}
  </span>;
}
