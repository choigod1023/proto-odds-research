import { HOME_LEAGUES } from "./pair-picks.js";

const clockKey = (date) => {
  const match = String(date || "").match(/^(\d{2}\.\d{2}).*?(\d{2}:\d{2})/);
  return match ? `${match[1]} ${match[2]}` : null;
};

/** 일정에는 있지만 같은 리그, 같은 시각의 프로토 상품이 아직 없는 국내와 아시아 경기. */
export function awaitingOdds(liveGames, offered, monthDay, now = Date.now(), sport = "") {
  const priced = new Set((offered || []).map((game) => `${game.league}|${clockKey(game.date)}`));
  const rows = Array.isArray(liveGames) ? liveGames : Object.values(liveGames || {});
  const seen = new Set();
  return rows.filter((game) => {
    const time = String(game?.start || "").match(/T(\d{2}:\d{2}).*\+09:00$/)?.[1];
    const key = [game?.league, game?.start, game?.home, game?.away].join("|");
    if (!time || seen.has(key) || !HOME_LEAGUES.has(game.league) || game.md !== monthDay
      || (sport && game.sport !== sport) || game.finished || game.cancelled || game.postponed
      || !(Date.parse(game.start) > now) || priced.has(`${game.league}|${monthDay} ${time}`)) return false;
    seen.add(key);
    return true;
  }).map(({ league, start, home, away }) => ({ league, time: start.slice(11, 16), home, away }))
    .sort((a, b) => a.time.localeCompare(b.time) || a.league.localeCompare(b.league));
}
