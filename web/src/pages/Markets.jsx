import OverallAccuracy from "../components/OverallAccuracy.jsx";
import RecommendationResults from "../components/RecommendationResults.jsx";
import BaseballSituation from "../components/BaseballSituation.jsx";
import MatchProgress from "../components/MatchProgress.jsx";
import { useEffect, useMemo, useRef, useState } from "react";
import { Card, GradeBadge, Nav, OddsChip, Stat } from "../components/ui.jsx";
import FavoriteControls from "../components/FavoriteControls.jsx";
import SelectionReview from "../components/SelectionReview.jsx";
import { FAVORITES_KEY, SPORTS, readFavorites, isFavoriteGame, addSelection, selectionKey } from "../lib/explorer-preferences.js";
import { matchEvidence } from "../lib/match-evidence.js";
import PredictionPanel from "../components/PredictionPanel.jsx";
import TodayPicksBoard from "../components/TodayPicksBoard.jsx";
import MatchDetailHeader from "../components/MatchDetailHeader.jsx";
import MatchUpdateNotice from "../components/MatchUpdateNotice.jsx";
import { outcomeDisplayLabel } from "../lib/match-refresh-notice.js";
import PregameRecommendation, { FeaturedPickPerformance, GamePickPerformance } from "../components/PregameRecommendation.jsx";
import { gamePicks, savedGamePick } from "../lib/game-pick.js";
import PairPicks from "../components/PairPicks.jsx";
import { awaitingOdds } from "../lib/awaiting-odds.js";
import { HOME_LEAGUES, pairPicks } from "../lib/pair-picks.js";
import { pregameRecommendation } from "../lib/pregame-recommendation.js";
import GameInfoModal from "../components/GameInfoModal.jsx";
import PickProbabilities from "../components/PickProbabilities.jsx";
import MarketCandidateComparison from "../components/MarketCandidateComparison.jsx";
import MarketRecommendations, { currentMarketRecommendations, savedMarketRecommendations, resultLabel, marketModelLabel, validationLabel, MarketRecommendationPerformance, isPassRecommendation, PASS_TEXT } from "../components/MarketRecommendations.jsx";
import MarketPickComparison from "../components/MarketPickComparison.jsx";
import { ESTIMATE_MESSAGE, PROBABILITY_EXPLANATION } from "../lib/probability-copy.js";
import BetSaveDialog from "../components/BetSaveDialog.jsx";
import { AiDecisionPath } from "../components/AiDisclosure.jsx";
import { displayCommentary } from "../lib/commentary.js";
import { day, dayTag, formLine, gcls, gradeOf, hhmm, kstMMDD,
  nextKstDateRefreshDelay, odds, pct, sgn } from "../lib/fmt.js";
import { infoTabs, pitcherMetrics, sourceFor, starterFor, teamRecordFor,
  unavailableFor } from "../lib/game-info.js";
import { performanceAnalysis } from "../lib/performance-analysis.js";
import { buildDecisionViewModel, resolveDecisionOption } from "../lib/decision-view-model.js";
import { usesTipsterVote, tipsterPolicyInfo, tipsterVoteSummary, tipsterWithholdLabel, isMarketFallback } from "../lib/fixed-tipster-policy.js";
import { repriceGameOdds, rowsForGame, unlinkedOfferGames } from "../lib/live-odds.js";
import { alignTodayRecommendations, buildTodayMemberships,
  todaySelectionForGame } from "../lib/unified-recommendation.js";
import { usePolledData } from "../lib/poll.js";
import { createPollLoader } from "../lib/poll-loader.js";
import { startForegroundPoll } from "../lib/foreground-poll.js";
import { useMatchData } from "../lib/use-match-data.js";
import { mergeMatchDetail, readFixtureHistory, shouldRefreshDetailList } from "../lib/match-data.js";
import { availableToday, nextTodayRefreshDelay } from "../lib/today-plan.js";
import { freshnessStatus, isLiveFeedDelayed, isDataStale, waitingLabel } from "../lib/data-freshness.js";
import { decisionFrozen, gamePhase, nextDecisionFreeze, PHASE_LABEL, recommendationOutcome, scheduledAt } from "../lib/match-status.js";
import { predictionForGame } from "../lib/game-prediction.js";
import { savedLivePrediction } from "../lib/saved-live-prediction.js";
import { commentaryMethod, directPickReason } from "../lib/recommendation.js";
import { compactTeamPlayerLine } from "../lib/team-preview.js";
import { deduplicateGameCards } from "../lib/game-dedup.js";
import { missingMarketFixtures } from "../lib/missing-market-fixtures.js";
import { matchesGameMarketFilters } from "../lib/game-list-filter.js";
import { recordedMarketOffers } from "../lib/recorded-market-offers.js";
import { isOvernightGame, matchesGameDate } from "../lib/game-date-filter.js";
import { attachTimeline, buildLiveIndex, fixtureTimelinePath, mergeLiveFeed, readFixtureTimeline } from "../lib/live-feed.js";
import { gameStatusLabel } from "../lib/match-status.js";

// 모든 동적 상태는 수집 머신의 SQLite-backed API에서 직접 받는다.
import { apiUrl } from '../lib/api-origin.js';
const LIVE_URL = [apiUrl('/api/live-scores-summary'), apiUrl('/api/live-scores')];

// 판정과 배당을 각각 DB API에서 받아 동일 화면 revision으로 합친다.
const ODDS_URL = [apiUrl('/api/live-odds-summary'), apiUrl('/api/live-odds')];
const RECOMMENDATION_URL = [apiUrl('/api/today-recommendations-summary'), apiUrl('/api/today-recommendations')];
const GRADES_URL = apiUrl('/api/loss-grades');

/** DB-backed API를 주기적으로 조회하고 마지막 정상 응답을 메모리에 유지한다. */
function usePoll(url, ms) {
  const [state, setState] = useState({ data: null, checked: false });
  useEffect(() => {
    const loader = createPollLoader({ current: url }, ({ data }) => setState((old) => ({
      data: url === LIVE_URL && data.current ? mergeLiveFeed(old.data, data.current) : data.current,
      checked: true,
    })));
    const stopPolling = startForegroundPoll(loader.load, ms);
    return () => {
      stopPolling();
      loader.stop();
    };
  }, [url, ms]);
  return state;
}

const useLive = () => usePoll(LIVE_URL, 15000);
const useLiveOdds = () => usePoll(ODDS_URL, 120000);

const SCORE_UNIT_LABEL = {
  bs: "득점",
  sc: "골",
  bk: "득점",
  vl: "세트",
};

// 새 생성기가 한 번 돌기 전의 정적 JSON도 빈칸으로 보이지 않게 한다. 이 fallback은
// 경기 전 λ 평균만 보여주며 상위 스코어 확률은 원장 연동 데이터가 온 뒤 표시한다.
function scoreForecastForView(game) {
  if (game?.score_forecast) return game.score_forecast;
  if (!["경기전", "배당대기"].includes(game?.status) || game?._liveStarted) return null;
  const home = Number(game?.lam_home);
  const away = Number(game?.lam_away);
  if (!Number.isFinite(home) || !Number.isFinite(away)) return null;
  return {
    status: "shadow",
    affects_probability: false,
    expected_scores: {
      home,
      away,
      total: home + away,
      unit: SCORE_UNIT_LABEL[game.sport] || "득점",
    },
    contract: { score_unit_label: SCORE_UNIT_LABEL[game.sport] || "득점" },
    top_scorelines: [],
  };
}

/** 프로토 표기와 네이버 표기가 다르므로(마이말린 ↔ 마이애미) 별칭까지 키로 넣는다.
 *
 * ⚠️ 키에 **날짜(MM.DD)를 반드시 포함**한다. 팀 조합만으로 잡으면 MLB 3~4연전에서
 *    어제 경기와 오늘 경기가 뭉개진다 — 정산 경기 55건 중 37건이 어긋났었다. */

function marketHistoryForGame(game, liveOdds) {
  const rows = rowsForGame(game, liveOdds?.markets?.[String(game?.round)]);
  const history = liveOdds?.history?.[String(game?.round)] || {};
  return rows.flatMap((row) => (history[String(row.game_no)] || []).map((entry) => ({
    ...entry, gameNo: String(row.game_no),
  })));
}

export default function Markets() {
  // ⚠️ 예전엔 처음 한 번만 fetch 했다. 수집기는 30분마다 새 JSON 을 올리는데
  //    화면이 첫 로드에 멈춰 있어 새로고침을 눌러야만 바뀌었다. 이제 스스로 갱신한다.
  const { data } = usePolledData({ grades: GRADES_URL }, 300000);   // 5분
  const { grades } = data;
  // Git push·Pages 배포와 분리하여 판정 지연을 막는다.
  const [allMatches, setAllMatches] = useState(false);
  const [accuracyOpen, setAccuracyOpen] = useState(false);
  const [resultsOpen, setResultsOpen] = useState(() =>
    !globalThis.matchMedia?.("(max-width: 700px)").matches);
  const { data: livePicks, checked: picksChecked, error: picksError, savedAt: picksSavedAt, retry: retryPicks } = useMatchData(`/api/matches?scope=${allMatches ? 'all' : 'recent'}`);
  const { data: accuracyData, error: accuracyError, retry: retryAccuracy } = useMatchData(accuracyOpen ? '/api/matches?scope=performance' : null);
  const d = livePicks;
  const { data: liveOdds, checked: liveOddsChecked } = useLiveOdds();
  const { data: liveToday } = usePoll(RECOMMENDATION_URL, 120000);
  const results = useMatchData(resultsOpen && liveToday && !("recommendation_history" in liveToday)
    ? '/api/today-recommendations' : null, 120000);
  const { data: directLiveFeed, checked: liveChecked } = useLive();
  const liveFeed = directLiveFeed;
  const liveIndex = useMemo(() => buildLiveIndex(liveFeed), [liveFeed]);
  const [freezeClock, setFreezeClock] = useState(0);
  useEffect(() => {
    if (!d) return;
    const games = [...(d.live || []), ...(d.past || [])];
    let timer;
    const schedule = () => {
      clearTimeout(timer);
      const now = Date.now();
      const next = nextDecisionFreeze(games, now);
      if (Number.isFinite(next)) timer = setTimeout(refresh, Math.min(next - now, 2147483647));
    };
    const refresh = () => { setFreezeClock(Date.now()); schedule(); };
    const onVisible = () => { if (document.visibilityState === "visible") refresh(); };
    schedule();
    document.addEventListener("visibilitychange", onVisible);
    return () => { clearTimeout(timer); document.removeEventListener("visibilitychange", onVisible); };
  }, [d]);
  // A score refresh must not recalculate every market probability.
  const repricedGames = useMemo(() => new Map(
    [...(d?.live || []), ...(d?.past || [])]
      .filter((game) => !decisionFrozen(game))
      .map((game) => [game, repriceGameOdds(game, liveOdds?.odds?.[String(game.round)],
        liveOdds?.generated_at || null, liveOdds?.markets?.[String(game.round)])]),
  ), [d, liveOdds]);
  // 실시간 가격 revision을 페이지 최상단에서 한 번만 합친다. 오늘 조합·경기 카드·
  // 배당 비교가 서로 다른 가격 시점을 읽지 않게 같은 객체를 아래로 전달한다.
  const synchronized = useMemo(() => {
    if (!d) return null;
    const merge = (games) => (games || []).map((game) => {
      const liveState = liveOf(liveIndex, game);
      // 킥오프 뒤에는 사전 배당·선택 revision을 동결한다. 라이브 배당으로 덮어쓰면
      // 저장한 판정 원장의 selection/offer가 어긋나 사전 픽이 사라진다.
      const frozen = decisionFrozen(game, Math.max(Date.now(), freezeClock));
      const repriced = liveState || frozen ? game : repricedGames.get(game) || game;
      // 저장 파일에 과거의 재계산 표식이 남아 있어도 T-30 이후에는 사전 결정을
      // 그대로 고정한다. 라이브 중 "재계산 대기"로 되돌아가면 안 된다.
      const frozenGame = frozen
        ? { ...repriced, _decisionFrozen: true, _liveOddsChanged: false }
        : repriced;
      return liveState ? { ...frozenGame, _liveState: liveState, _liveStarted: true,
        _liveFeedAt: liveFeed?.generated_at || null } : frozenGame;
    });
    return { ...d, live: merge(d.live), past: merge(d.past) };
  }, [d, repricedGames, liveIndex, liveFeed?.generated_at, freezeClock]);

  if (picksChecked && !synchronized) return <Shell><Empty>
    <p role="alert">서버 응답이 늦어지고 있습니다. 5초마다 자동으로 다시 불러옵니다.</p>
    <button type="button" onClick={retryPicks} className="mt-3 min-h-11 rounded-lg border border-rule px-4">지금 다시 시도</button>
  </Empty></Shell>;
  if (!synchronized) return <Shell><LoadingMatches /></Shell>;
  // 경기 원장의 생성 시각이 낡았더라도 현재 회차 배당을 방금 정상 수집했다면 화면
  // 전체를 중단하지 않는다. 각 경기 선택은 repriceGameOdds가 최신 가격으로 다시
  // 판정하며, 식별자가 어긋나는 경우에는 기존 fail-close 규칙이 그대로 막는다.
  const freshness = freshnessStatus({
    staticGeneratedAt: synchronized.generated_at,
    liveGeneratedAt: liveOdds?.generated_at,
    liveChecked: liveOddsChecked,
  });
  const stale = freshness === "stale";

  return (
    <Shell>
      {allMatches && !picksChecked && <p role="status">과거·전체 경기 목록을 불러오는 중입니다.</p>}
      {picksSavedAt && <p role="status">{kstStamp(picksSavedAt)}에 받은 목록입니다. 새 목록을 불러오고 있습니다.</p>}
      {picksError && !picksSavedAt && <p role="status">경기 목록 갱신에 실패했습니다. 마지막 정상 목록을 유지합니다. <button onClick={retryPicks}>다시 시도</button></p>}
      {livePicks?.view?.day && livePicks.view.day !== new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Seoul'}).format(new Date()) && <p role="status">날짜 변경 후 목록 갱신 대기 중입니다. {livePicks.view.day}에 준비한 마지막 정상 목록이며 새 경기가 아직 빠져 있을 수 있습니다.</p>}
      <nav className="section-nav page-jump" aria-label="이 화면에서 이동">
        <a href="#picks">추천</a><a href="#match-results">경기 목록</a>
        <a href="#results" onClick={() => setResultsOpen(true)}>성적</a>
        {liveOdds?.generated_at && <small>배당 {kstStamp(liveOdds.generated_at).slice(5)} 갱신</small>}
      </nav>
      <section id="match-list"><GameList data={synchronized} grades={grades} caps={grades?.odds_caps}
        stale={stale} today={liveToday} marketOdds={liveOdds} liveGeneratedAt={liveFeed?.generated_at} liveGames={liveFeed?.games} liveChecked={liveChecked} onRefreshList={retryPicks} onRequestAll={() => setAllMatches(true)} /></section>
      <section id="results" aria-label="성적">
      <details className="match-results-disclosure" open={resultsOpen}
        onToggle={(event) => setResultsOpen(event.currentTarget.open)}>
        <summary><span>최근 추천 결과와 성적</span><span className="match-results-chevron" aria-hidden="true" /></summary>
        {resultsOpen && <div className="match-results-content">
          {results.data || (liveToday && "recommendation_history" in liveToday)
            ? <RecommendationResults today={results.data || liveToday} data={synchronized} odds={liveOdds} />
            : results.error
              ? <button type="button" onClick={results.retry}>추천 결과 다시 불러오기</button>
              : <p role="status">추천 결과를 불러오는 중입니다.</p>}
          <GamePickPerformance data={synchronized.game_pick_performance} />
          <FeaturedPickPerformance data={synchronized.featured_pick_performance} />
          <MarketRecommendationPerformance data={synchronized.market_recommendation_performance} />
        </div>}
      </details>
      <p><a href="./dashboard.html#per-event-shadow">경기별 새 픽 가상 비교 · 선택/보류 사유와 정산 성적 보기</a></p>
      <details className="overall-accuracy-secondary" onToggle={event => setAccuracyOpen(event.currentTarget.open)}><summary>전체 사전 픽 성적 보기</summary>
        {accuracyOpen && (accuracyData ? <OverallAccuracy data={accuracyData} /> : <p role="status">{accuracyError ? '성적을 불러오지 못했습니다.' : '전체 성적을 불러오는 중입니다.'}{accuracyError && <button onClick={retryAccuracy}>다시 시도</button>}</p>)}
      </details>
      </section>
    </Shell>
  );
}

function LoadingMatches() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const started = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);
  const message = seconds >= 12
    ? "경기 데이터가 많아 정리하는 중입니다. 잠시만 기다려 주세요."
    : seconds >= 4
      ? "최신 배당과 저장된 사전 예측을 맞추고 있습니다."
      : "오늘 경기와 배당을 불러오고 있습니다.";
  return (
    <section className="match-loading" role="status" aria-live="polite" aria-busy="true">
      <div className="match-loading-head">
        <div><span className="loading-spinner" aria-hidden="true" /><b>경기 데이터 불러오는 중</b></div>
        <small>{seconds ? `${seconds}초` : "연결 중"}</small>
      </div>
      <p>{message}</p>
      <div className="match-loading-grid" aria-hidden="true">
        {[0, 1, 2].map((item) => (
          <div className="match-loading-card" key={item}>
            <i className="loading-line is-short" /><i className="loading-line is-title" />
            <div><i className="loading-chip" /><i className="loading-chip" /><i className="loading-chip" /></div>
            <i className="loading-line" /><i className="loading-line is-medium" />
          </div>
        ))}
      </div>
    </section>
  );
}

/** 진행 중이면 실시간 점수를, 아니면 null. 정산 표시는 기존 로직이 맡는다.
 *  프로토 date 는 '07.31(금) 08:10' 꼴이라 앞 5글자가 MM.DD 다. */
function liveOf(idx, g) {
  const m = idx.get(`${g.home}|${g.away}|${String(g.date || "").slice(0, 5)}`);
  if (!m || m.status === "BEFORE") return null;
  return m;
}

const KST_FORMAT = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

function kstStamp(value) {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return String(value || "-");
  const parts = Object.fromEntries(
    KST_FORMAT.formatToParts(date).map(({ type, value: part }) => [type, part]),
  );
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
}

// `갱신` 은 데이터가 만들어진 시각, `확인` 은 브라우저가 마지막으로 받아 본 시각이다.
// 둘을 나눠 적어야 "화면이 멈춘 건지, 서버가 안 만든 건지"가 구분된다.
function Shell({ children }) {
  return (
    <div className="proodd-workbench explorer-page mx-auto max-w-[1180px] px-5 pb-20">
      <Nav current="markets.html" />
      <header className="market-header">
        <div>
          <h1>오늘의 경기</h1>

        </div>

      </header>
      {children}
    </div>
  );
}

const Empty = ({ children }) => (
  <div className="py-7 text-center text-[13px] text-ink3">{children}</div>
);

function useTodayClock(today) {
  const [clock, setClock] = useState(() => Date.now());
  useEffect(() => {
    let timer;
    const schedule = () => {
      const now = Date.now();
      setClock(now);
      clearTimeout(timer);
      timer = setTimeout(schedule, nextTodayRefreshDelay(today, now));
    };
    const onVisible = () => { if (document.visibilityState === "visible") schedule(); };
    schedule();
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", schedule);
    window.addEventListener("pageshow", schedule);
    window.addEventListener("online", schedule);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", schedule);
      window.removeEventListener("pageshow", schedule);
      window.removeEventListener("online", schedule);
    };
  }, [today]);
  return clock;
}

/* ── 경기별 예측 목록 ─────────────────────────────────────────── */
const STATUS = [
  ["", "전체"], ["live", "진행 중"], ["upcoming", "예정"],
  ["finished", "종료"], ["pending", "상태 확인 중"], ["unlinked", "원천 회차 미연결"],
];

export function GameList({ data, grades, caps, stale, today, marketOdds, liveGeneratedAt, liveGames, liveChecked = false, onRequestAll, onRefreshList }) {
  const [openedGame, setOpenedGame] = useState(null);
  const detailPath = openedGame?._detail_key && data.view?.revision
    ? `/api/match-detail?key=${encodeURIComponent(openedGame._detail_key)}&revision=${encodeURIComponent(data.view.revision)}` : null;
  const detail = useMatchData(detailPath, 0);
  const recoveredPath = useRef(null);
  useEffect(() => {
    if (!detailPath) { recoveredPath.current = null; return; }
    if (shouldRefreshDetailList(detailPath, detail.errorStatus, recoveredPath.current)) {
      recoveredPath.current = detailPath;
      onRefreshList?.();
    }
  }, [detailPath, detail.errorStatus, onRefreshList]);
  const [betDraft, setBetDraft] = useState(null);
  const [favorites, setFavorites] = useState(readFavorites);
  const [storageNotice, setStorageNotice] = useState("");
  const [selections, setSelections] = useState([]);
  const [leagueToggles, setLeagueToggles] = useState({});
  const [reviewOpen, setReviewOpen] = useState(false);
  const [notice, setNotice] = useState("");
  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(""), 5000);
    return () => clearTimeout(timer);
  }, [notice]);
  const toggleFavorite = (key) => {
    const next = favorites.includes(key) ? favorites.filter((value) => value !== key) : [...favorites, key];
    setFavorites(next);
    try { localStorage.setItem(FAVORITES_KEY, JSON.stringify(next)); setStorageNotice(""); }
    catch { setStorageNotice("기기 저장 공간을 사용할 수 없어 즐겨찾기를 이 화면에서만 유지합니다."); }
  };
  useEffect(() => {
    const sync = (event) => { if (event.key === FAVORITES_KEY || event.key === null) setFavorites(readFavorites()); };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);
  const selectOption = (game, option) => {
    setSelections((items) => addSelection(items, game, option));
    setNotice("");
    setOpenedGame(null);
  };
  // ⚠️ 날짜 기본값은 **오늘**이다. 전체로 두면 목록이 미래 경기로 뒤덮인다 —
  //    2026-08-13 실측: 예정 189건 중 165건(87%)이 아직 배당도 안 나온 8/14 이후
  //    경기였고, 정작 오늘 살 수 있는 6건이 그 속에 묻혔다. 스크롤하면
  //    '배당 대기'만 줄줄이 보여서 "오늘 건데 왜 배당이 없냐"로 읽힌다.
  //    이 페이지의 제목이 '오늘 뭘 사면 덜 잃나' 다. 기본값이 그걸 보여줘야 한다.
  // 날짜는 실제 MM.DD 대신 상대값으로 보관한다. 페이지를 자정 너머 계속 열어
  // 두어도 "오늘"이 어제 날짜에 고정되지 않고 새 KST 날짜를 따라간다.
  const [f, setF] = useState({ st: "", lg: "", mk: "", rd: "", q: "",
                               dt: "today", sp: "", fav: false, rec: false });
  const [dateClock, setDateClock] = useState(() => Date.now());

  useEffect(() => {
    let timer;
    const refreshDate = () => setDateClock(Date.now());
    const scheduleMidnight = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        refreshDate();
        scheduleMidnight();
      }, nextKstDateRefreshDelay());
    };
    const refreshWhenVisible = () => {
      if (document.visibilityState === "visible") {
        refreshDate();
        scheduleMidnight();
      }
    };
    scheduleMidnight();
    document.addEventListener("visibilitychange", refreshWhenVisible);
    window.addEventListener("focus", refreshWhenVisible);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", refreshWhenVisible);
      window.removeEventListener("focus", refreshWhenVisible);
    };
  }, []);

  // ⚠️ 적중률을 올리는 지렛대는 '뭘 고르나' 가 아니라 **'어느 경기를 버리나'** 다.
  //    실측: 전부 65.9% → 최저배당 ≤1.3 인 경기만 77.6%. ROI 도 같이 좋아진다.
  const [cap, setCap] = useState(0);          // 0 = 제한 없음
  const pool = useMemo(
    () => deduplicateGameCards([...(data.live || []), ...(data.past || [])]),
    [data]);
  const unlinkedPool = useMemo(() => missingMarketFixtures(data, marketOdds), [data, marketOdds]);
  const offerGames = useMemo(() => [...(data.live || []),
    ...(isDataStale(marketOdds?.generated_at) ? [] : unlinkedOfferGames(unlinkedPool, marketOdds))],
  [data, unlinkedPool, marketOdds]);
  const recommendationClock = useTodayClock(today);
  const clock = Math.max(recommendationClock, dateClock);
  const alignedToday = useMemo(() => alignTodayRecommendations(today, pool), [today, pool]);
  const activeToday = useMemo(
    () => stale ? { ...alignedToday, plans: [], solo: null, candidates: [] } : availableToday(alignedToday, clock),
    [alignedToday, clock, stale],
  );
  // 조합 재계산은 미래 경기만 사용하되, 사전 추천 표시는 시작·종료 뒤에도 원장에 남긴다.
  const todayMemberships = useMemo(() => buildTodayMemberships(alignedToday), [alignedToday]);
  const modalSummary = openedGame && (pool.find((game) =>
    String(game.year ?? data.year ?? "") === String(openedGame.year ?? data.year ?? "") &&
    game.sport === openedGame.sport && String(game.round) === String(openedGame.round) && game.date === openedGame.date &&
    game.home === openedGame.home && game.away === openedGame.away &&
    game.league === openedGame.league) || openedGame);
  const readHistory = useMemo(() => (path, signal) => readFixtureHistory(path, signal,
    '/api/live-odds', (feed) => marketHistoryForGame(openedGame, feed)), [openedGame]);
  const currentScore = modalSummary?._liveState;
  const { data: detailedScore } = useMatchData(currentScore && !("timeline" in currentScore)
    ? fixtureTimelinePath(currentScore) : null, 15000, readFixtureTimeline);
  const historyKey = openedGame && JSON.stringify([String(openedGame.round), openedGame.home, openedGame.away, openedGame.date]);
  const { data: history } = useMatchData(historyKey && marketOdds && !("history" in marketOdds)
    ? '/api/fixture-odds-history?key=' + encodeURIComponent(historyKey) : null, 120000, readHistory);
  const modalGame = useMemo(() => {
    const game = modalSummary && mergeMatchDetail(modalSummary, detail.data, data.view?.revision);
    return game && { ...game,
      _liveState: attachTimeline(game._liveState, detailedScore),
      _marketHistory: history || marketHistoryForGame(game, marketOdds),
    };
  }, [modalSummary, detail.data, data.view?.revision, marketOdds, detailedScore, history]);
  const modalSelection = modalGame && !stale &&
    !(modalGame._liveOddsChanged && !decisionFrozen(modalGame))
    ? todaySelectionForGame(todayMemberships, modalGame.options || [], modalGame.round)
    : { option: null, membership: null };

  const uniq = (a) => [...new Set(a)].filter((v) => v != null && v !== "");
  const leagues = useMemo(() => uniq([...pool, ...unlinkedPool].map((g) => g.league)).sort(), [pool, unlinkedPool]);
  const markets = useMemo(
    () => uniq(pool.flatMap((g) => [...(g.options || []).map((o) => o.market), g.prediction_record?.market])).sort(), [pool]);
  const rounds = useMemo(() => uniq([...pool, ...unlinkedPool].map((g) => g.round).filter((round) => round != null && round !== "").map(String)).sort((a, b) => b - a), [pool, unlinkedPool]);

  const choicesFresh = !stale && !isDataStale(today?.generated_at)
    && !isDataStale(today?.source_generated_at || today?.generated_at);
  const choiceNow = Math.max(clock, Date.now());
  const loss = choicesFresh && currentLossChoice(activeToday.loss_choice, offerGames, choiceNow);
  const hit = choicesFresh && currentLossChoice(activeToday.hit_choice, offerGames, choiceNow);
  const choiceCards = CHOICE_CARDS.map((card) => {
    const published = activeToday[`${card.arm}_choice`];
    const choice = card.arm === "hit" ? hit : card.arm === "loss" ? loss
      : choicesFresh && currentLossChoice(published, offerGames, choiceNow);
    return { ...card, choice, record: today?.choice_performance?.[card.arm],
      reason: choice ? null : !choicesFresh ? "자료 갱신이 늦어져 선택을 멈췄습니다"
        : published ? "배당이 바뀌었거나 경기가 시작되어 다시 계산하고 있습니다"
        : activeToday.choice_reasons?.[`${card.arm}_choice`] || "조건에 맞는 경기가 없습니다" };
  });
  const offerFor = (pick) => {
    const game = offerGames.find((row) => matchesLossOffer(row, pick));
    const option = game?.options.find((o) => isPickOption(o, pick));
    return option && !decisionFrozen(game, choiceNow) ? { game, option } : null;
  };
  const pickState = (pick) => {
    const offer = offerFor(pick);
    return !offer ? "closed" : selections.some((item) => item.key === selectionKey(offer.game, offer.option)) ? "selected" : "open";
  };
  const selectPick = (pick) => {
    const offer = offerFor(pick);
    if (offer) selectOption(offer.game, offer.option);
  };
  const marketCandidates = choicesFresh
    ? currentMarketCandidates(activeToday.market_candidates, offerGames, choiceNow) : [];
  const pairGroups = stale || isDataStale(marketOdds?.generated_at) ? null
    : pairPicks(pool, marketOdds.markets, choiceNow);
  const inLossChoice = (game) => Boolean(loss && loss.picks.some((pick) => matchesLossOffer(game, pick)));
  const games = useMemo(() => {
    const q = f.q.trim().toLowerCase();
    return pool.filter((g) =>
      (!f.st || (f.st !== "unlinked" && gamePhase(g) === f.st)) &&
      (!f.sp || g.sport === f.sp) &&
      (!f.fav || isFavoriteGame(g, favorites)) &&
      (!f.rec || inLossChoice(g)) &&
      (!f.lg || g.league === f.lg) &&
      (!f.rd || String(g.round) === f.rd) &&
      // 날짜 — 회차는 여러 날에 걸쳐 있어서(93회차만 08.07~08.10) 회차 필터로는
      // '오늘 살 수 있는 것'을 못 고른다. 경기일로 직접 거른다.
      matchesGameDate(g, f.dt, clock) &&
      (!q || [g.home, g.away, g.league].join(" ").toLowerCase().includes(q)))
      .sort((a, b) => {
        const order = { live: 0, pending: 1, upcoming: 2, finished: 3 };
        return order[gamePhase(a)] - order[gamePhase(b)]
          || day(a.date).localeCompare(day(b.date))
          || String(a.league).localeCompare(String(b.league))
          || String(a.date).localeCompare(String(b.date));
      });
  }, [pool, f, clock, favorites, todayMemberships, stale]);

  const liveObserved = Date.parse(liveGeneratedAt);
  const liveDelayed = liveChecked && isLiveFeedDelayed(liveGeneratedAt)
    && pool.some((game) => String(game.date || "").slice(0, 5) === kstMMDD(0, clock)
      && scheduledAt(game) != null && scheduledAt(game) <= clock && gamePhase(game) !== "finished");

  const phaseCounts = pool.filter((g) => {
    const q = f.q.trim().toLowerCase();
    return (!f.sp || g.sport === f.sp) && (!f.fav || isFavoriteGame(g, favorites)) && (!f.rec || inLossChoice(g)) &&
      (!f.lg || g.league === f.lg) &&
      (!f.rd || String(g.round) === f.rd) &&
      matchesGameDate(g, f.dt, clock) &&
      (!q || [g.home, g.away, g.league].join(" ").toLowerCase().includes(q)) &&
      matchesGameMarketFilters(g, f.mk, cap);
  }).reduce((counts, game) => {
    const phase = gamePhase(game);
    counts[phase] = (counts[phase] || 0) + 1;
    return counts;
  }, {});

  const selectPhase = (phase) => {
    setF((current) => ({ ...current, st: current.st === phase ? "" : phase }));
  };

  // 배당에만 있는 경기는 원장이나 추천 생성 없이 별도 안내한다.
  const missingCandidates = (f.fav || f.rec || f.mk || cap) ? [] :
    unlinkedPool.filter((g) =>
      (!f.sp || g.sport === f.sp) && (!f.lg || g.league === f.lg) &&
      (!f.rd || String(g.round) === f.rd) && matchesGameDate(g, f.dt, clock) &&
      (!f.q.trim() || [g.home, g.away, g.league].join(" ").toLowerCase().includes(f.q.trim().toLowerCase())));
  const linkedMissingCount = missingCandidates.filter(g => g.linkedGame).length;
  // A linked fixture can still be pending; retain that uncertainty in the count.
  const statusUnknownCount = missingCandidates.filter(g => !g.linkedGame ||
    gamePhase(g.linkedGame, g.linkedGame._liveState, clock) === "pending").length;
  const awaiting = ["today", "tomorrow"].includes(f.dt) && !(f.st || f.fav || f.rec || f.lg || f.mk || f.rd || f.q.trim() || cap)
    ? awaitingOdds(liveGames, [...pool, ...unlinkedPool], kstMMDD(f.dt === "today" ? 0 : 1, clock), clock, f.sp) : [];
  const missingFixtures = !f.st || f.st === "unlinked" ? missingCandidates : [];
  const filteredGames = games.filter((game) => matchesGameMarketFilters(game, f.mk, cap));
  const leagueGroups = [];
  for (const game of filteredGames) {
    const key = JSON.stringify([game.sport || "", game.league || "기타 리그"]);
    let group = leagueGroups.find((entry) => entry.key === key);
    if (!group) { group = { key, sport: game.sport, league: game.league || "기타 리그", games: [] }; leagueGroups.push(group); }
    group.games.push(game);
  }
  // 진행 중인 경기가 있는 리그, 국내와 아시아 리그 순서로 먼저 보여 준다.
  const leagueRank = (group) => (group.games.some((game) => gamePhase(game) === "live") ? 0 : 2) + (HOME_LEAGUES.has(group.league) ? 0 : 1);
  leagueGroups.sort((a, b) => leagueRank(a) - leagueRank(b));
  useEffect(() => { setLeagueToggles({}); }, [f, cap]);
  const renderLeagueGames = (leagueGames) => {
  const rows = [];
  let cur = null, n = 0;
  for (const g of leagueGames) {
    const opts = (g.options || []).filter((o) => !f.mk || o.market === f.mk);
    const wait = g.status === "배당대기";
    if (!matchesGameMarketFilters(g, f.mk, cap)) continue;
    const todaySelection = wait || stale || (g._liveOddsChanged && !decisionFrozen(g))
      ? { option: null, membership: null }
      : todaySelectionForGame(todayMemberships, g.options || [], g.round);
    const highlightedToday = todaySelection.membership?.recommended === true;
    n++;
    const phase = gamePhase(g);
    const key = `${phase} · ${g.league} · ${day(g.date)}`;
    if (key !== cur) {
      cur = key;
      // '오늘/내일' 을 헤더에 박아 둔다. 전체 보기에서도 눈으로 갈리게 —
      // 필터를 걸어야만 구분되면 목록을 훑는 사람에게는 없는 기능이다.
      const tag = isOvernightGame(g, clock) ? "전날 시작 · 계속 추적" : dayTag(g.date);
      rows.push(
        <div key={`h${key}${n}`} className="mt-[18px] mb-1.5 flex items-center gap-1.5 text-[12px] font-semibold tracking-[.03em] text-ink3">
          {tag && (
            <span className={`rounded-[4px] px-[5px] py-[2px] text-[12px] ${
              tag === "오늘" ? "bg-ink text-paper" : "border border-rule text-ink2"}`}>
              {tag}
            </span>
          )}
          <span className={`match-phase-tag is-${phase}`}>{PHASE_LABEL[phase]}</span>
          <span>{g.league} · {day(g.date)}</span>
        </div>);
    }
    rows.push(<Game key={`${g.league}${g.home}${g.away}${g.date}${n}`} g={g} opts={opts} wait={wait}
      grades={grades} lv={g._liveState || null} stale={stale} generatedAt={data.generated_at}
      year={data.year} todayMembership={todaySelection.membership}
      todayOption={todaySelection.option} highlightedToday={highlightedToday}
      onOpen={setOpenedGame} selections={selections} onSaveBet={selectOption} />);
  }

    return rows;
  };

  const detailFilterCount = [f.fav, f.rec, f.st, f.lg, f.mk, f.rd, cap].filter(Boolean).length;
  const capRow = cap ? (caps || []).find((c) => c.cap === cap) : null;
  return (
    <>

      {modalSummary && !modalGame && <GameInfoModal title={`${modalSummary.home} vs ${modalSummary.away}`} onClose={() => setOpenedGame(null)}>
        <p role="status">{detail.error ? '상세 정보를 불러오지 못했거나 경기 데이터가 갱신됐습니다. 목록 갱신 후 다시 시도해 주세요.' : '경기 상세 정보를 불러오는 중입니다.'}</p>
        {detail.error && <button onClick={() => { onRefreshList?.(); detail.retry(); }}>다시 시도</button>}
      </GameInfoModal>}
      {modalGame && <GameInfoModal title={`${modalGame.home} vs ${modalGame.away}`} onClose={() => setOpenedGame(null)}>
<details className="detail-favorites"><summary>팀·리그 즐겨찾기</summary><FavoriteControls game={modalGame} favorites={favorites} onToggle={toggleFavorite} /></details>
        <Game g={modalGame} opts={modalGame.options || []} wait={modalGame.status === "배당대기"}
          grades={grades} lv={modalGame._liveState || null} stale={stale}
          generatedAt={data.generated_at} year={data.year} detailOnly marketPerformance={data.market_recommendation_performance}
          todayMembership={modalSelection.membership} todayOption={modalSelection.option}
          highlightedToday={modalSelection.membership?.recommended === true}
          selections={selections} onSaveBet={selectOption} />
      </GameInfoModal>}
      {stale && (
        <div className="mb-5 rounded-lg border border-amber-300 bg-amber-50 px-5 py-4 text-amber-950">
          <b className="text-[15px]">데이터 갱신이 지연되고 있습니다</b>
          <p className="mt-1 text-[13px] leading-6">마지막 생성 이후 3시간이 지나 경기 판정을 멈췄습니다. 수집이 복구되면 경기별 판정과 배당가 자동으로 다시 표시됩니다.</p>
        </div>
      )}
      {!stale && isDataStale(data.generated_at) && (
        <div role="status" className="mb-4 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-[13px] text-amber-950">
          <b>경기별 판정 목록 갱신 지연</b>
          <p>배당·점수가 갱신되어도 경기별 판정 목록은 별도로 지연될 수 있습니다. 새 배당에만 있는 경기는 아래 미연결 목록에 표시합니다. 사전 픽이나 공식 경기 상태가 확인된 것은 아닙니다.</p>
          <small>마지막 판정 생성: {kstStamp(data.generated_at)} KST</small>
        </div>
      )}
      {liveDelayed && (
        <div role="status" className="mb-4 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-[13px] text-amber-950">
          <b>실시간 점수 갱신 지연</b>
          <p>경기 전 픽과 확률은 그대로 보관합니다. 현재 적중 확률은 최신 점수가 확인되면 다시 계산합니다.</p>
          {Number.isFinite(liveObserved) && <small>마지막 수집: {new Date(liveObserved).toLocaleString("ko-KR", { timeZone: "Asia/Seoul" })} (KST)</small>}
        </div>
      )}
      <section id="picks" aria-label="추천">
        <PairPicks groups={pairGroups} onSelect={selectOption}
          isSelected={(game, option) => selections.some((item) => item.key === selectionKey(game, option))} />
        <div className="mb-3 grid gap-3 sm:grid-cols-2">
          {choiceCards.map(({ arm, ...card }) => <Choice key={arm} {...card} pickState={pickState} onSelect={selectPick} />)}
        </div>
        <MarketCandidates rows={marketCandidates} pickState={pickState} onSelect={selectPick} />
        <p className="mt-0 mb-4 text-[13px] text-ink3">프로토 마진을 넘는 우위를 입증한 모델은 없습니다. 추천은 손실을 줄이는 쪽을 고른 것입니다</p>
      </section>
      <div className="filter-shell">
        <div className="sport-switch" aria-label="종목 필터">{SPORTS.map(([value, label]) =>
          <button type="button" key={label} aria-pressed={f.sp === value} onClick={() => setF({ ...f, sp: value, lg: "" })}>{label}</button>)}</div>
        <div className="filter-primary">
          <div className="date-switch" aria-label="경기 날짜">
            <button type="button" aria-pressed={f.dt === "yesterday"} onClick={() => setF({ ...f, dt: "yesterday" })}>어제</button>
            <button type="button" aria-pressed={f.dt === "today"} onClick={() => setF({ ...f, dt: "today" })}>오늘</button>
            <button type="button" aria-pressed={f.dt === "tomorrow"} onClick={() => setF({ ...f, dt: "tomorrow" })}>내일</button>
            <button type="button" aria-pressed={!f.dt} onClick={() => { onRequestAll?.(); setF({ ...f, dt: "" }); }}>전체</button>
          </div>
          <div className="team-search">
            <input aria-label="팀 또는 리그 검색" type="search" placeholder="팀 또는 리그 검색" value={f.q}
              onChange={(e) => setF({ ...f, q: e.target.value })} />
          </div>
        </div>
        <details className="advanced-filters">
          <summary><span>상세 조건{detailFilterCount > 0 ? ` · ${detailFilterCount}개 적용 중` : ""}</span><small>즐겨찾기 · 리그 · 마켓 · 회차 · 배당</small></summary>
        <div className="favorite-filter-row"><button type="button" className="favorite-filter" aria-pressed={f.fav} onClick={() => setF({ ...f, fav: !f.fav })}>☆ 즐겨찾기만</button>
          <button type="button" className="favorite-filter" aria-pressed={f.rec} onClick={() => setF({ ...f, rec: !f.rec })}>덜 잃는 선택만 보기</button>
          </div>
        <details className="favorite-manager"><summary>즐겨찾기 관리 · {favorites.length}개</summary>

          {favorites.length ? <div className="favorite-controls">{favorites.map((key) => {
            const [sport, league, type, name] = JSON.parse(key);
            return <button type="button" key={key} onClick={() => toggleFavorite(key)} aria-label={name + " 즐겨찾기 제거"}>{SPORTS.find(([code]) => code === sport)?.[1] || sport} · {league} · {type === "team" ? name : "리그 전체"} ×</button>;
          })}</div> : <p>등록한 즐겨찾기가 없습니다. 경기 상세에서 팀이나 리그를 선택하세요.</p>}
          {storageNotice && <p role="status">{storageNotice}</p>}
        </details>
          <div className="filter-grid">
            <label>상태
              <select className="filter-select" value={f.st} onChange={(e) => setF({ ...f, st: e.target.value })}>
                {STATUS.map(([v, l]) => <option key={l} value={v}>{l}</option>)}
              </select>
            </label>
            <Sel label="리그" v={f.lg} opts={leagues} on={(v) => setF({ ...f, lg: v })} cls="filter-select" />
            <Sel label="마켓" v={f.mk} opts={markets} on={(v) => setF({ ...f, mk: v })} cls="filter-select" />
            <Sel label="회차" v={f.rd} opts={rounds} on={(v) => setF({ ...f, rd: v })} cls="filter-select" suffix="회차" />
            <label>최저배당
              <select className="filter-select" value={cap} onChange={(e) => setCap(Number(e.target.value))}>
                <option value={0}>제한 없음</option>
                {(caps || []).filter((c) => c.cap).map((c) => (
                  <option key={c.cap} value={c.cap}>≤{c.cap} · 적중 {(c.hit * 100).toFixed(0)}%</option>
                ))}
              </select>
            </label>

          </div>
          <div className="filter-actions">
            <button type="button" onClick={() => { setF({ st: "", lg: "", mk: "", rd: "", q: "", dt: "today", sp: "", fav: false, rec: false }); setCap(0); }}>조건 초기화</button>
          </div>
        </details>
      </div>
      <div className="match-section-title" id="match-results">
        <h2>경기 목록</h2>
        <div className="match-phase-counts" aria-label="경기 상태 필터">
          <button type="button" className="is-live" aria-pressed={f.st === "live"} onClick={() => selectPhase("live")}>진행 중 {phaseCounts.live || 0}</button>
          <button type="button" aria-pressed={f.st === "pending"} onClick={() => selectPhase("pending")}>상태 확인 중 {phaseCounts.pending || 0}</button>
          <button type="button" aria-pressed={f.st === "upcoming"} onClick={() => selectPhase("upcoming")}>예정 {phaseCounts.upcoming || 0}</button>
          <button type="button" aria-pressed={f.st === "finished"} onClick={() => selectPhase("finished")}>종료 {phaseCounts.finished || 0}</button>
          {(missingCandidates.length > 0 || f.st === "unlinked") && <button type="button" aria-pressed={f.st === "unlinked"} onClick={() => selectPhase("unlinked")}>원천 회차 미연결 {missingCandidates.length}건 · 다른 회차 연결 {linkedMissingCount}건 · 상태 확인 필요 {statusUnknownCount}건</button>}
          <button type="button" aria-pressed={!f.st} onClick={() => selectPhase("")}>전체 항목 {Object.values(phaseCounts).reduce((sum, count) => sum + count, 0) + missingCandidates.length}건</button>
        </div>
      </div>
      <div className="league-list" aria-label="리그별 경기">
        <details className="pick-method"><summary>픽을 고르는 기준</summary><p>픽은 승패, 핸디캡, 언더오버 가운데 배당 기준 적중확률이 가장 높은 쪽입니다. 농구와 배구는 배당이 너무 낮지 않게 1.4배 이상에서 먼저 고릅니다. 2024~2026년 재현은 적중 63.9%, 수익률 −10.3%로, 승패만 고를 때(56.7%, −12.2%)보다 나았지만 여전히 평균 손실입니다.</p></details>
        <p className="league-list-hint" role="status">{leagueGroups.length}개 리그 · {filteredGames.length}경기{missingFixtures.length ? ` · 미연결 경기 ${missingFixtures.length}건 별도` : ""} </p>
        {awaiting.length > 0 && <div className="awaiting-odds" role="status">
          <b>아직 프로토 배당이 없는 국내·아시아 경기 {awaiting.length}건</b>
          <ul>{awaiting.map((game) => <li key={[game.league, game.time, game.home].join("|")}>{game.time} · {game.league} · {game.home} vs {game.away}</li>)}</ul>
          <small>배당이 나오면 목록과 추천에 자동으로 추가됩니다.</small>
        </div>}
        {leagueGroups.map((group, index) => {
          const open = leagueToggles[group.key] ?? (index === 0 || (HOME_LEAGUES.has(group.league) && index < 3));
          const liveCount = group.games.filter((game) => gamePhase(game) === "live").length;
          const lossChoiceCount = group.games.filter(inLossChoice).length;
          const sportName = SPORTS.find(([value]) => value === group.sport)?.[1] || group.sport;
          return <section className={"league-group" + (open ? " is-open" : "")} key={group.key}>
            <h3><button type="button" className="league-heading" aria-expanded={open}
              aria-controls={"league-games-" + index} onClick={(event) => {
                setLeagueToggles((current) => ({ ...current, [group.key]: !open }));
                const target = event.currentTarget;
                requestAnimationFrame(() => target.scrollIntoView({ block: "nearest", behavior: "auto" }));
              }}>
              <span className="league-sport">{sportName}</span><span className="league-name">{group.league}<small>{group.games.length}경기{liveCount ? " · 진행 중 " + liveCount : ""}</small></span>
              {lossChoiceCount > 0 && <span className="recommendation-badge" title="과거에도 평균 손실이 난 구간">덜 잃는 선택 {lossChoiceCount}</span>}
              <span aria-hidden="true" className="league-chevron">{open ? "−" : "+"}</span>
            </button></h3>
            <div id={"league-games-" + index} hidden={!open} className="league-games">{open && renderLeagueGames(group.games)}</div>
          </section>;
        })}
        {f.st && f.st !== "unlinked" && missingCandidates.length > 0 && <p role="status">선택한 상태에는 포함하지 않은 원천 회차 미연결 항목 {missingCandidates.length}건이 있습니다. 다른 회차 연결 {linkedMissingCount}건 · 상태 확인 필요 {statusUnknownCount}건입니다. 위의 ‘원천 회차 미연결’에서 볼 수 있습니다.</p>}
        {missingFixtures.length > 0 && <section className="league-group" aria-label="배당에서 확인된 미연결 경기">
          <h3>배당에서 확인된 미연결 경기 {missingFixtures.length}건</h3>
          <p role="status">해당 회차의 경기 목록에 연결되지 않아 저장된 사전 픽을 확인할 수 없습니다. 다른 회차에 같은 경기가 확인되면 해당 경기 정보를 열 수 있습니다. 배당 문서 생성: {kstStamp(marketOdds.generated_at)} KST{isDataStale(marketOdds.generated_at) || Date.parse(marketOdds.generated_at) > Date.now() + 5000 ? " · 문서가 오래됐거나 시각이 올바르지 않습니다" : ""}. 개별 가격의 관측 시각은 확인되지 않았습니다. 이 목록에는 상품 탭이 없습니다.</p>
          <ul>{missingFixtures.map((g) => <li key={JSON.stringify([g.year, g.round, g.sport, g.league, g.date, g.home, g.away])}>
            {SPORTS.find(([code]) => code === g.sport)?.[1] || g.sport} · {g.round}회 · {g.league} · {g.date} · {g.home} vs {g.away} · {g.linkedGame ? <>현재 경기정보는 {g.linkedGame.round}회에 연결 <button type="button" onClick={() => setOpenedGame(g.linkedGame)}>경기 상세 보기</button></> : "상태 확인 필요"}
            {g.sourceRows.map((row, index) => <span key={index}> · 원천 게임번호 {row.gameNo || "미기재"}, 상태 표기 {row.status || "미기재"}, 결과 표기 {row.result || "미기재"}</span>)}
          </li>)}</ul>
        </section>}
        {!leagueGroups.length && !missingFixtures.length && <Empty>
          {f.fav ? "즐겨찾기와 현재 조건에 맞는 경기가 없습니다." : "조건에 맞는 경기가 없습니다."}
          <button className="empty-reset" onClick={() => { setF({ st: "", lg: "", mk: "", rd: "", q: "", dt: "today", sp: "", fav: false, rec: false }); setCap(0); }}>전체 경기로 돌아가기</button>
        </Empty>}
      </div>
      <details className="recommendation-overview"><summary>과거 관심 픽과 사전 기록 보기</summary>

        <TodayPicksBoard games={[...(data.live || []), ...(data.past || [])]} today={today} currentToday={alignedToday} now={clock} onOpenGame={setOpenedGame} />
      </details>
      {(notice || selections.length > 0) && <div className="selection-float">
        {notice && <p className="selection-notice" role="status">{notice} <a href="dashboard.html">내 기록 →</a></p>}
        {selections.length > 0 && <div className="selection-dock"><span><b>✓ 내 선택 {selections.length}</b><small>아직 기록에 저장되지 않았습니다</small></span>
          <button type="button" onClick={() => setReviewOpen(true)}>목록 확인 →</button></div>}
      </div>}
      {reviewOpen && !betDraft && <SelectionReview items={selections} onClose={() => setReviewOpen(false)}
        onRemove={(key) => setSelections((items) => items.filter((item) => item.key !== key))}
        onSave={(item) => { setReviewOpen(false); setBetDraft(item); }} />}
      {betDraft && <BetSaveDialog draft={betDraft} onClose={() => { setBetDraft(null); setReviewOpen(true); }}
        onSaved={() => { setSelections((items) => items.filter((item) => item.key !== betDraft.key)); setNotice("내 기록에 저장했습니다. 선택 당시 정보와 이후 결과를 추적할 수 있습니다."); }} />}
    </>
  );
}

const Sel = ({ label, v, opts, on, cls, suffix = "" }) => (
  <label className="flex items-center gap-1.5">{label}
    <select className={cls} value={v} onChange={(e) => on(e.target.value)}>
      <option value="">전체</option>
      {opts.map((o) => <option key={o} value={o}>{o}{suffix}</option>)}
    </select>
  </label>
);

const historyTime = (value) => {
  const stamp = new Date(value);
  return Number.isNaN(stamp.getTime()) ? "시각 미상" : stamp.toLocaleString("ko-KR", {
    timeZone: "Asia/Seoul", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  });
};

function MarketHistory({ rows }) {
  if (!rows?.length) return null;
  const grouped = rows.reduce((result, row) => {
    const key = `${row.gameNo}|${row.market}`;
    if (!result.has(key)) result.set(key, []);
    result.get(key).push(row);
    return result;
  }, new Map());
  const groups = [...grouped.entries()]
    .map(([key, entries]) => ({ key, entries }))
    .filter(({ entries }) => entries.length > 1);
  if (!groups.length) return null;
  return <details className="mb-3 rounded border border-rule2 bg-panel px-3 py-2 text-[12px]">
    <summary className="cursor-pointer font-semibold text-ink">배당·기준점 변경 이력</summary>
    <div className="mt-2 space-y-3">
      {groups.map(({ key, entries }) => <div key={key}>
        <b>{entries[0].market} · 게임번호 {entries[0].gameNo}</b>
        <ol className="mt-1 space-y-1 text-ink2">
          {entries.map((entry, index) => {
            const previous = entries[index - 1];
            const probabilityDelta = entry.probabilities?.map((value, selectionIndex) =>
              previous?.probabilities?.[selectionIndex] == null ? null
                : (Number(value) - Number(previous.probabilities[selectionIndex])) * 100);
            const lineDelta = previous?.line == null || entry.line == null
              ? null : Number(entry.line) - Number(previous.line);
            return <li key={`${entry.observed_at}-${index}`} className="border-t border-rule2 pt-1 first:border-0">
              <span className="tnum">{historyTime(entry.observed_at)}</span>
              {" · "}<strong>{entry.label || "기준점 없음"}</strong>
              {lineDelta ? <em className="ml-1 not-italic text-amber-700">(기준점 {lineDelta > 0 ? "+" : ""}{lineDelta})</em> : null}
              {" · 배당 "}{(entry.odds || []).map((value) => Number(value).toFixed(2)).join(" / ")}
              {entry.probabilities?.length ? <span>
                {" · 예상 적중 "}{entry.probabilities.map((value, selectionIndex) => {
                  const delta = probabilityDelta?.[selectionIndex];
                  return `${Math.round(Number(value) * 1000) / 10}%${delta == null || Math.abs(delta) < .01 ? "" : ` (${delta > 0 ? "+" : ""}${delta.toFixed(1)}%p)`}`;
                }).join(" / ")}
              </span> : null}
            </li>;
          })}
        </ol>
      </div>)}

    </div>
  </details>;
}

function matchesLossOffer(game, pick) {
  return !game._liveStarted && game.status === "경기전" && !game._liveOddsChanged
    && String(game.round) === String(pick.round) && game.home === pick.home && game.away === pick.away
    && game.date === pick.date && game.league === pick.league && game.sport === pick.sport
    && game.options?.some((o) => isPickOption(o, pick));
}

function isPickOption(o, pick) {
  return String(o.게임번호) === String(pick.game_no)
    && o.market === pick.market && (o.label || "") === (pick.market_label || "")
    && o.선택 === pick.sel && Number(o.배당) === pick.odds;
}

// 과거 재현 수치: 2024~2026년 460회차, 회차당 한 장 (위키 2026-12-25 기록).
const CHOICE_CARDS = [
  { arm: "hit", title: "적중 우선", note: "홀짝을 뺀 전 마켓에서 적중확률이 가장 높은 선택입니다. 배당이 낮아 수익률이 더 좋지는 않습니다" },
  { arm: "loss", title: "덜 잃는 선택", note: "과거 평균 손실이 가장 작은 선택입니다" },
];

// 대표 픽이 아닌 마켓도 같은 기준으로 고른 선택을 함께 보여 준다.
function OtherPicks({ picks, isSelected, onSelect }) {
  if (!picks.length) return null;
  return <span className="grid gap-1" role="group" aria-label="다른 마켓 픽">
    <small>다른 마켓 픽</small>
    {picks.map(({ option, probability }) => <span key={option.offer_id} className="rounded border border-rule2 px-2 py-0.5">
      <b>{option.market}{option.label ? ` ${option.label}` : ""} · {option.선택}</b> · <span className="tnum">{odds(option.배당)}배</span> · 적중확률 {pct(probability)}
      {onSelect && <button type="button" className="bet-record-button ml-2" disabled={isSelected(option)} onClick={() => onSelect(option)}
        aria-label={`${option.market} ${option.선택} 선택 목록에 담기`}>{isSelected(option) ? "✓ 담김" : "담기"}</button>}
    </span>)}
  </span>;
}

function PickButton({ pick, pickState, onSelect }) {
  if (!onSelect) return null;
  const state = pickState?.(pick);
  return <button type="button" className="bet-record-button" disabled={state !== "open"} onClick={() => onSelect(pick)}
    aria-label={`${pick.match} ${pick.market} ${pick.sel} 선택 목록에 담기`}>
    {state === "selected" ? "✓ 담김" : state === "open" ? "담기" : "마감"}</button>;
}

// Never shorten a stale two-leg comparison into a purported single-game offer.
export function currentLossChoice(choice, games, now) {
  if (![1, 2].includes(choice?.legs) || !Array.isArray(choice.picks) || choice.picks.length !== choice.legs
      || choice.picks.some((pick) => !pick || (!pick.event_key && choice.legs === 2))
      || !(choice.historical_expected_roi < 0 && choice.actual_odds < 5)) return null;
  const [a, b] = choice.picks;
  if (b ? a.round !== b.round || a.event_key === b.event_key : a.single_eligible !== true) return null;
  return choice.picks.every((pick) => Date.parse(pick.kickoff_at) > now
    && pick.odds > 1 && pick.odds < 5 && pick.historical_roi < 0
    && games?.some((game) => matchesLossOffer(game, pick))) ? choice : null;
}

export function currentMarketCandidates(rows, games, now) {
  return (rows || []).filter((row) => Date.parse(row.kickoff_at) > now
    && games?.some((game) => matchesLossOffer(game, row)));
}

const lossText = (roi) => "−" + Math.abs(roi * 100).toFixed(1) + "%";
const hitText = (probability) => (probability * 100).toFixed(1) + "%";

export function MarketCandidates({ rows, pickState, onSelect }) {
  if (!rows.length) return null;
  const counts = rows.reduce((result, row) => ({ ...result, [row.market]: (result[row.market] || 0) + 1 }), {});
  return <details className="mb-4 rounded border border-rule p-4 text-[13px]">
    <summary className="cursor-pointer font-semibold">전 마켓 후보 {rows.length}개 · {Object.entries(counts).map(([market, count]) => `${market} ${count}`).join(" · ")}</summary>
    <p className="mt-2 mb-0 text-ink3">경기와 마켓마다 가장 유력한 선택을 시장 기준 적중확률이 높은 순서로 보여 줍니다. 추천이 아닙니다</p>
    <ol className="m-0 mt-2 max-h-[420px] list-none overflow-y-auto p-0">
      {rows.map((row) => <li key={[row.round, row.game_no, row.market, row.market_label, row.sel].join("|")} className="tnum border-t border-rule2 py-2">
        <b>{row.market} {row.market_label} {row.sel} · {odds(row.odds)}배 · 적중 {hitText(row.market_prob)}</b>
        <span className="block text-ink3">{row.round}회차 {row.game_no} · {row.date} · {row.league} · {row.match}{row.single_eligible ? " · 한경기구매" : ""} · 과거 평균 {lossText(row.historical_roi)}</span>
        <PickButton pick={row} pickState={pickState} onSelect={onSelect} />
      </li>)}
    </ol>
  </details>;
}

const RESULT_TEXT = { hit: "적중", miss: "실패", void: "무효" };
const signedText = (value) => (value < 0 ? "−" : "+") + Math.abs(value * 100).toFixed(1) + "%";

export function ChoiceRecord({ record }) {
  if (!record) return null;
  return <div className="border-t border-rule2 pt-2">
    <p className="tnum m-0 font-semibold">실제 성적 · {record.settled > 0
      ? `${record.settled}장 정산 · 적중률 ${record.hit_rate == null ? "없음" : hitText(record.hit_rate)} · 수익률 ${signedText(record.roi)}`
      : record.recorded > 0 ? `결과 대기 ${record.recorded}장` : "아직 확정된 기록이 없습니다"}</p>
    <p className="m-0 text-ink3">하루 한 장, 첫 경기 30분 전 선택을 고정해 같은 금액으로 계산합니다{record.settled > 0 && record.pending > 0 ? ` · 결과 대기 ${record.pending}장` : ""}</p>
    {record.recent?.length > 0 && <details>
      <summary className="cursor-pointer">최근 기록 보기</summary>
      <ul className="m-0 list-none p-0">{record.recent.map((ticket) => <li key={ticket.day} className="tnum border-t border-rule2 py-1">
        <b>{ticket.day} · {RESULT_TEXT[ticket.result] || "결과 대기"}{ticket.result ? ` · ${signedText(ticket.profit)}` : ""}</b>
        {ticket.picks.map((p, index) => <span key={index} className="block text-ink3">{p.match} · {p.market} {p.market_label} {p.sel} · {odds(p.odds)}배{p.result ? ` · ${RESULT_TEXT[p.result]}` : ""}</span>)}
      </li>)}</ul>
    </details>}
  </div>;
}

export function Choice({ title, note, choice, record, reason, pickState, onSelect }) {
  return <section className="grid content-start gap-2 rounded-lg border border-rule bg-panel px-4 pt-4 pb-1 text-[13px]" aria-label={title}>
    <h2 className="m-0 text-[16px] font-semibold">{title} · {choice ? choice.legs === 1 ? "한경기구매" : "2폴" : "패스"}</h2>
    {!choice && reason && <p className="m-0" role="status">{reason}</p>}
    {choice && choice.picks.map((p) => <div key={p.event_key} className="pick-line">
      <p className="tnum m-0">
        <b className="block text-[14px]">{p.match}</b>
        <span className="block">{p.market} {p.market_label} {p.sel} · {odds(p.odds)}배</span>
        <span className="block text-ink3">{p.round}회차 {p.game_no}{p.date ? ` · ${p.date}` : ""} · {p.historical_source === "market_bins" && p.market + " "}{p.bin}배 구간 과거 평균 {lossText(p.historical_roi)}</span>
      </p>
      <PickButton pick={p} pickState={pickState} onSelect={onSelect} />
    </div>)}
    {choice?.market_hit_prob > 0 && <p className="tnum m-0 font-semibold">시장 기준 적중확률 {hitText(choice.market_hit_prob)}</p>}
    {choice?.legs === 2 && <p className="tnum m-0">합산 {odds(choice.actual_odds)}배 · 과거 환급률 기준 추정 {lossText(choice.historical_expected_roi)}</p>}
    <details className="pick-more"><summary>고르는 기준과 실제 성적</summary>
      <p className="mt-0 mb-2 text-ink3">{note}</p>
      <ChoiceRecord record={record} />
    </details>
  </section>;
}

export function Game({ g: source, opts, wait, grades, lv, stale, generatedAt, year, todayMembership,
  todayOption, highlightedToday, onSaveBet, onOpen, selections = [], detailOnly = false, marketPerformance }) {
  // T-30 이후에는 경기 전에 기록한 전 마켓 픽을 그대로 보여 주고 그 픽으로 채점한다.
  const savedPick = source._liveStarted || decisionFrozen(source) ? savedGamePick(source) : null;
  const g = savedPick ? { ...source, prediction_record: savedPick.record } : source;
  // 같은 마켓의 두 선택지가 같은 등급이면 '=' — 어느 쪽을 사도 같아 고를 근거가 없다
  const tie = useMemo(() => {
    const by = {}, t = {};
    opts.forEach((o) => {
      const k = o.market + (o.label || "");
      (by[k] = by[k] || []).push(gradeOf(grades, o["배당"])?.grade);
    });
    Object.entries(by).forEach(([k, v]) => { if (v.length === 2 && v[0] && v[0] === v[1]) t[k] = true; });
    return t;
  }, [opts, grades]);

  // 경기별 선택은 생성기가 확정한 시장 기준 스냅샷만 쓴다. 클라이언트는 별도의
  // 모델 최대확률을 골라 새 추천을 만들지 않는다.
  const done = g.status === "정산";
  const liveClosed = g._liveStarted === true;
  const phase = gamePhase(g, lv);
  const kickoff = scheduledAt(g);
  const started = liveClosed || phase !== "upcoming" || (kickoff != null && kickoff <= Date.now());
  const locked = started || decisionFrozen(g);
  const saved = savedLivePrediction(g, lv);
  const predictionUnavailable = !g.prediction_record
    && (done || g.prediction_status === "prediction_ledger_required");
  const prediction = wait || stale || predictionUnavailable || g._liveOddsChanged
    ? null : predictionForGame(opts);
  const votePolicy = usesTipsterVote(g);
  const voteInfo = tipsterPolicyInfo(g);
  const voteWithheld = votePolicy && (voteInfo?.status !== "applied" || g.decision_snapshot?.action === "withhold");
  const picks = locked || wait || stale || predictionUnavailable || g._liveOddsChanged || lv?.cancelled || lv?.postponed
    ? [] : gamePicks(g.options, g.sport);
  const mainPick = picks[0] || savedPick;
  const displayedOption = mainPick ? mainPick.option : voteWithheld ? null : (locked && saved?.option)
    || (!started ? (votePolicy ? resolveDecisionOption(g) : todayOption || prediction?.option) : null) || null;
  const pick = displayedOption ? {
    o: displayedOption,
    g: gradeOf(grades, displayedOption["배당"]),
    tie: false,
  } : null;
  // 프로토 정산은 경기가 끝나고도 한참 뒤다. 그 사이를 실시간 점수가 메운다.
  // 필터 집계와 카드 본문이 반드시 같은 상태 판정을 사용해야 한다. 단순히
  // finished=false만 보면 갱신이 끊긴 중계 스냅샷이 카드에 영원히 LIVE로 남는다.
  const playing = phase === "live";
  const finished = phase === "finished";
  const disruption = lv?.cancelled ? "경기 취소" : lv?.postponed ? "경기 연기" : null;
  const rawOutcome = recommendationOutcome(g, lv);
  const outcome = { ...rawOutcome, label: outcomeDisplayLabel(rawOutcome) };
  // 첫 게시값으로 고정된 사전 픽이, 지금 시장 기준으로는 반대쪽이 유리해진 경우.
  // 픽은 바꾸지 않고 "조건이 바뀌었다"만 알린다(이미 배팅한 사용자를 위해).
  const drift = (!playing && !finished && !done && g.pick_drift
    && g.pick_drift.market_selection
    && g.pick_drift.market_selection !== g.pick_drift.pinned_selection)
    ? g.pick_drift : null;
  const waitText = wait ? waitingLabel(g, { generatedAt, year }) : null;
  // 정산 점수가 있으면 그걸 쓰고(확정), 없으면 실시간 점수로 채운다.
  const score = (done && g.score)
    || (outcome.source === "score" && g.sport === "sc" && lv?.regular_time_score)
    || (lv && lv.home_score != null && lv.away_score != null
        ? [lv.home_score, lv.away_score] : null);
  const analysis = wait || stale || predictionUnavailable || started
    ? null : performanceAnalysis(g, pick?.o || null, displayCommentary(g));
  const decision = analysis?.decision || buildDecisionViewModel(g, pick?.o || null);
  const forecast = analysis?.prediction;
  const fallbackForecast = disruption || (started && !saved ? "사전 예측 기록 없음" : g._liveOddsChanged
    ? "배당 변경 · 재계산 대기"
    : stale
    ? "최신 데이터 확인 필요"
    : predictionUnavailable
      ? (g.status === "결과확인" ? "정산 결과 확인 필요" : "사전 예측 기록 없음")
      : waitText === "상태 확인 불가"
      ? "경기 상태 확인 필요"
      : wait
        ? "배당 자료 확인 중"
        : "분석 자료 확인 중");
  const openingProbability = saved?.openingProbability ?? null;
  const currentProbability = mainPick?.probability ?? decision.probability.final ?? pick?.o?.["시장확률"];
  const hybridApplied = !votePolicy && Boolean(decision.tipster && decision.probability.final != null);
  const voteSummary = tipsterVoteSummary(voteInfo);
  const liveProbability = playing ? saved?.estimate : null;
  const probabilityMessage = ESTIMATE_MESSAGE[saved?.estimateStatus || "missing_opening"];
  const compactPlayers = compactTeamPlayerLine(analysis?.teamPreviews);
  const pendingLabel = g._liveOddsChanged ? "재계산" : stale ? "중단" : "보류";
  // 자료가 없다는 사실만으로 미발표라고 단정한 기존 해설은 노출하지 않는다.
  const insightGame = wait
    ? { ...g, 해설: null, 해설기본: null }
    : g;
  const resultHeadline = outcome.record
    ? `${outcome.record.market}${outcome.record.label ? ` ${outcome.record.label}` : ""} ${outcome.record.selection}`
    : null;
  const todayLabel = todayMembership?.recommended ? "관심 픽 · 수익성 미검증" : null;
  const evidence = stale || g._liveOddsChanged ? { frozen: false, facts: [], summary: "" } : matchEvidence(g, pick?.o);
  const selectedForGame = selections.filter((item) => ["sport", "league", "round", "date", "home", "away"].every((key) => String(item.game[key]) === String(g[key])));
  const selected = pick && selections.some((item) => item.key === selectionKey(g, pick.o));
  const marketRecommendations = locked ? savedMarketRecommendations(g).filter(({ item }) => item.offer_id !== savedPick?.option.offer_id) : wait || stale || disruption ? [] : currentMarketRecommendations(g, g.options || opts);
  const recommendation = locked ? pregameRecommendation(g, { frozen: true })
    : !wait && !stale && !disruption ? pregameRecommendation(g) : null;
  const oddsOption = (!locked && recommendation?.option) || pick?.o;
  const oddsGrade = !locked && recommendation ? gradeOf(grades, recommendation.price) : pick?.g;
  const pass = pick && !mainPick && isPassRecommendation((locked && g.prediction_record) || g.decision_snapshot, started);
  const pickPrice = Number(pick?.o?.배당);
  // 오른쪽 추천 칸과 같은 픽을 왼쪽에 한 번 더 적지 않는다.
  const pickInChip = Boolean(mainPick) && phase === "upcoming" && !disruption && !liveClosed && !wait;
  const Row = "button";
  const Surface = detailOnly ? "div" : Card;
  return (
    <Surface className={detailOnly ? "match-detail-view" : `match-card is-${phase} result-${outcome.state}`}>
      {detailOnly && <MatchDetailHeader game={g} score={score} phase={phase}
        probabilityLabel={mainPick ? "배당 기준 적중확률" : votePolicy ? "배당 기반 시장확률" : undefined}
        pass={pass} predictionTitle={mainPick ? "전 마켓 예측 픽" : votePolicy ? (voteWithheld ? tipsterWithholdLabel(voteInfo) : isMarketFallback(voteInfo) ? "시장 확률 기준 · 픽스터 없음" : "픽스터 투표") : undefined}
        status={disruption || (playing ? `LIVE · ${lv?.status_text || "진행 중"}` : gameStatusLabel(g, lv))} option={pick?.o}
        openingProbability={voteWithheld && !mainPick ? null : locked ? openingProbability : currentProbability}
        estimate={liveProbability} message={probabilityMessage} capturedAt={saved?.capturedAt}
        recommended={highlightedToday} outcome={outcome} selected={selectedForGame.length > 0}
        recommendation={recommendation && <PregameRecommendation recommendation={recommendation} />}
        marketPicks={picks.length ? <OtherPicks picks={picks.slice(1)} isSelected={(option) => selections.some((item) => item.key === selectionKey(g, option))}
          onSelect={onSaveBet ? (option) => onSaveBet(g, option) : undefined} /> : marketRecommendations.length > 0 ? <MarketRecommendations recommendations={marketRecommendations}
          selected={(option) => selections.some((item) => item.key === selectionKey(g, option))}
          onSelect={onSaveBet ? (option) => onSaveBet(g, option) : undefined} /> : null}>
        <MatchProgress game={g} live={lv} phase={phase} score={score} />
        {playing && g.sport === "bs" && <BaseballSituation live={lv} />}
      </MatchDetailHeader>}
      {!detailOnly && <>
      <Row type={detailOnly ? undefined : "button"} className={detailOnly ? "match-detail-summary" : "match-row game-info-trigger"}
        aria-haspopup={detailOnly ? undefined : "dialog"}
        aria-label={detailOnly ? undefined : `${g.home} 대 ${g.away} 경기정보 열기`}
        onClick={detailOnly ? undefined : () => onOpen?.(source)}>
        <span className="tnum text-[12px] text-ink3">{hhmm(g.date)}</span>
        <span className="min-w-0 text-[13.5px] font-semibold">
          <span>
            {g.home}{" "}
            {score
              ? <span className="tnum text-[13px]" title={g["결과"] || ""}>
                  <b className={score[0] > score[1] ? "" : "font-normal text-ink3"}>{score[0]}</b>
                  <span className="px-[3px] font-normal text-ink3">:</span>
                  <b className={score[1] > score[0] ? "" : "font-normal text-ink3"}>{score[1]}</b>
                </span>
              : <span className="text-[12px] font-normal text-ink3">vs</span>}{" "}
            {g.away}
          </span>
          <small className="match-player-inline">
            {disruption || (playing ? `LIVE · ${lv.status_text || "진행 중"}` : done || finished ? `종료 · ${outcome.label}` : phase === "pending" ? gameStatusLabel(g, lv) : wait ? waitText : stale ? "데이터 갱신 지연" : "예정")} · {g.round}회차
            {g._liveLineChanged ? " · 기준점 변경 반영" : ""}
            {drift ? " · 라인 변동" : ""}
            {compactPlayers
              ? ` · ${compactPlayers}`
              : ""}
          </small>
        </span>
        <span className="match-call-inline">
          {highlightedToday && <span className="recommendation-badge">관심 픽 · 수익성 미검증</span>}
          {selectedForGame.length > 0 && <span className="selection-badge">✓ 내 선택 {selectedForGame.map((item) => item.option.선택).join(" · ")}</span>}
          {!pickInChip && <small>{phase === "finished" ? "예측 결과" : playing ? "실시간 경기" : mainPick ? "전 마켓 예측 픽" : pass ? "비교용 예측" : "사전 예측 픽"}</small>}
          {recommendation && <PregameRecommendation recommendation={recommendation} />}
          {recommendation && !locked && <small>시장별 사전 픽</small>}
          {!pickInChip && <b>{phase === "finished"
            ? `${outcome.label}${resultHeadline ? ` · ${resultHeadline}` : ""}`
            : pick ? <>
              {pick.o.market}{pick.o.label ? ` ${pick.o.label}` : ""} {pick.o.선택}
              {(mainPick || (recommendation && !locked)) && Number.isFinite(pickPrice) && pickPrice > 1 && <> · <span className="tnum">{odds(pickPrice)}배</span></>}
              {mainPick && ` · 적중확률 ${pct(mainPick.probability)}`}
              {todayLabel ? ` · ${todayLabel}` : ""}
            </>
            : marketRecommendations.length > 0 ? "승패 계열 사전 픽 없음" : forecast?.headline || fallbackForecast}</b>}
          {picks.length > 0 ? <OtherPicks picks={picks.slice(1)} /> : marketRecommendations.length > 0 && <span className="grid gap-1">
            {locked && <small>보존된 시장별 기록</small>}
            {marketRecommendations.map(({item, result}) => isPassRecommendation(item, locked)
              ? <span key={`${item.selection_id}|${item.offer_id}`} className="rounded border border-rule2 px-2 py-0.5 text-ink3">
                <b>{item.market} {item.label} · {item.selection}</b> · <span className="tnum">{odds(item.odds)}배</span>
                <small className="block">참고 기록{locked ? ` · ${resultLabel(result, {compact: true})}` : ""}</small>
              </span>
              : <span key={`${item.selection_id}|${item.offer_id}`} className="rounded border border-rule2 px-2 py-0.5">
              <b>{item.market} {item.label} · {item.selection}</b> · <span className="tnum">{odds(item.odds)}배</span>
              <small className="block">{locked ? resultLabel(result, {compact: true}) : marketModelLabel(item.model)} · {validationLabel(item)}</small>
            </span>)}
          </span>}
        </span>
        <span className="flex flex-wrap items-start gap-1.5">
          {playing || phase === "pending" ? <>
              {playing ? <span className="live-score-badge"><i />LIVE <b>{lv.status_text || "진행 중"}</b></span>
                : <OddsChip label="경기 상태" value="확인 중" />}
              <PickProbabilities openingProbability={openingProbability} estimate={liveProbability}
                phase={phase} message={probabilityMessage} compact />
            </>
            : disruption ? <OddsChip label="상태" value={disruption.replace("경기 ", "")} />
            : phase === "finished" ? <span className="flex flex-col items-end gap-1">
                <span className={`result-badge is-${outcome.state}`}>{outcome.label}</span>
                {Number(outcome.record?.odds) > 1 && <small className="tnum text-[12px] text-ink3">당시 배당 {odds(outcome.record.odds)}배</small>}
              </span>
            : liveClosed ? <OddsChip label="판정" value="마감" />
            : wait ? <OddsChip label="배당" value={stale ? "갱신 지연" : waitText === "상태 확인 불가" ? "확인 불가" : "확인 중"} />
            : mainPick ? <OddsChip label={`추천 · ${mainPick.option.market}${mainPick.option.label ? ` ${mainPick.option.label}` : ""}`}
                value={<>{mainPick.option.선택} {odds(mainPick.option.배당)}배<small className="block text-center font-normal">적중 {pct(mainPick.probability)}</small></>}
                grade={oddsGrade ? gcls(oddsGrade.grade) : "U"} highlighted title="이 경기의 추천 픽 · 전 마켓 비교 기준" />
            : oddsOption ? <OddsChip
                  label={!locked && recommendation && oddsOption.label ? `${oddsOption.선택} · ${oddsOption.label}` : oddsOption.선택}
                  value={odds(oddsOption.배당)}
                  grade={oddsGrade ? gcls(oddsGrade.grade) : "U"}
                  highlighted={!recommendation && highlightedToday}
                  title={`${!locked && recommendation ? "경기 전 1픽 · " : ""}${oddsOption.market}${oddsOption.label ? ` ${oddsOption.label}` : ""} · ${oddsOption.선택} 배당`} />
              : <OddsChip label="판정" value={pendingLabel} />}
        </span>
        {g.outside_preview && phase === "upcoming" && <span className="pregame-probability">외부 전망 · {g.outside_preview.publisher}: {g.outside_preview.team} 우세 (참고용 · 추천 계산에 쓰지 않음)</span>}
        {g.outside_picks && phase === "upcoming" && <span className="pregame-probability">외부 픽 · {g.outside_picks.publisher}: {g.outside_picks.picks.join(", ")} (참고용 · 추천 계산에 쓰지 않음)</span>}
        {!detailOnly && highlightedToday && evidence.summary && <span className="match-reason-preview"><b>경기력 근거</b> {evidence.summary}</span>}
        {votePolicy && !mainPick && !stale && !g._liveOddsChanged && <span className="pregame-probability">{voteSummary.text}{voteWithheld ? ` · ${tipsterWithholdLabel(voteInfo)}` : voteSummary.share !== null ? ` · 투표 ${(voteSummary.share * 100).toFixed(1)}% (지지율 · 예상 적중률 아님)` : ""}</span>}
        {!detailOnly && phase === "upcoming" && !recommendation && !mainPick && pick && !stale && !g._liveOddsChanged && <span className="pregame-probability">{votePolicy ? "배당 기반 시장확률" : locked ? "경기 전 확률" : hybridApplied ? "혼합 모델 확률" : "배당 기준 확률"} {locked ? (Number.isFinite(openingProbability) ? pct(openingProbability) : "기록 없음") : pct(currentProbability)} · {locked ? "경기 전 예상" : hybridApplied ? "시장 90% + 픽스터 10% · 수익성 미검증" : "현재 배당 기준"}</span>}
        {!detailOnly && !highlightedToday && evidence.summary && <span className="match-evidence-preview"><span>경기력</span> {evidence.summary}<span className="detail-link">상세 근거 ›</span></span>}
      </Row>
      </>}
      <MatchUpdateNotice game={g} phase={phase} />
      {detailOnly && <div className="match-detail">
        {phase === "pending" && lv && !lv.finished && !disruption && <p role="status" className="text-[12px] text-ink2">
          중계 업데이트가 늦어지고 있습니다. 표시된 점수는 마지막 확인 값이며, 경기 종료를 뜻하지 않습니다.
          {lv.observed_at && ` · 마지막 확인 ${new Date(lv.observed_at).toLocaleTimeString("ko-KR", { timeZone: "Asia/Seoul" })} (한국 시간)`}
        </p>}
        {evidence.facts.length > 0 && <section className="performance-evidence" aria-label="경기력 근거">
          <h3>{highlightedToday ? "선택 경기의 경기력 비교" : "경기력 비교"}</h3>
          {evidence.facts.length ? <ul>{evidence.facts.map((fact) => <li key={fact}>{fact}</li>)}</ul> : <p>{evidence.summary}</p>}
          <SourceStamp source={sourceFor(g)} />
        </section>}
        {pick && onSaveBet && <button type="button" className="pick-select-action" disabled={selected || stale || g._liveOddsChanged}
          onClick={() => onSaveBet(g, pick.o)}>{selected ? "✓ 선택 목록에 담김" : "이 픽을 선택 목록에 담기"}</button>}
        <MarketPickComparison game={g} options={g.options || opts} performance={marketPerformance}
          recommendations={liveClosed && !locked ? [] : marketRecommendations} />
        <MarketCandidateComparison game={insightGame} options={opts}
          blocked={wait || stale || locked || g._liveOddsChanged === true}
          onSelect={onSaveBet ? (option) => onSaveBet(g, option) : undefined} />
        <MarketHistory rows={g._marketHistory} />
        {g._liveLineChanged && (
          <div className="mb-3 rounded border border-amber-400 bg-amber-50 px-3 py-2 text-[12px] leading-6 text-amber-950" role="status">
            <b>핸디캡·언더오버 기준점 변경 반영</b>

          </div>
        )}
        {drift && (
          <div className="mb-3 rounded border border-amber-400 bg-amber-50 px-3 py-2 text-[12px] leading-6 text-amber-950" role="status">
            <b>배당 변화 · 경기 전 기록과 현재 배당 비교</b>
            <p>
              이 경기의 픽은 <b>{drift.pinned_market} {drift.pinned_selection}</b>
              {drift.pinned_odds != null ? ` (배당 ${odds(drift.pinned_odds)})` : ""}로
              안내됐습니다. 지금 배당 기준으로는{" "}
              <b>{drift.market_selection}</b>
              {drift.market_odds != null ? ` (배당 ${odds(drift.market_odds)})` : ""}가
              더 유력합니다. 이미 배팅하셨다면 조건이 바뀐 점만 참고하세요.
            </p>
          </div>
        )}
        {pick && decision.recommendationPriority === "reversal" && (
          <div className="mb-3 rounded border border-dashed border-sev2 bg-panel px-3 py-2 text-[12px] leading-6 text-ink2">
            <b className="text-ink">비교 방향 전환 · {pick.o.market}{pick.o.label ? ` ${pick.o.label}` : ""} {pick.o["선택"]}</b>
            {" · "}<span className="tnum">{odds(pick.o["배당"])}</span>
            {" · 시장 "}<span className="tnum">{pct(pick.o["시장확률"])}</span>
            {" · 구조 모델 차이 "}<span className="tnum">{sgn(Number(pick.o["모델확률"]) - Number(pick.o["시장확률"]))}p</span>

          </div>
        )}
        {wait && (
          <div className="rounded-[2px] border border-dashed border-rule px-2.5 py-2 text-[12px] text-ink3">
            {liveClosed
              ? "실시간 중계에서 경기 시작을 확인해 사전 판정과 구매 후보를 마감했습니다."
              : stale
              ? "오래된 데이터로는 배당 발표 여부를 판단하지 않습니다. 최신 수집이 확인될 때까지 기다려 주세요."
              : waitText === "상태 확인 불가"
                ? "경기 시작 시각이 지났지만 최신 상태를 확인하지 못했다."
                : "배당 자료를 확인하지 못했습니다. 미발매인지 수집 지연인지는 확인되지 않았습니다."}
          </div>
        )}
        {predictionUnavailable && (
          <div className="rounded-[2px] border border-dashed border-rule px-2.5 py-2 text-[12px] text-ink3">
            경기 전에 저장된 예측 원장이 없어 현재 공식으로 과거 추천을 재구성하지 않습니다.
          </div>
        )}
        <MatchInsight g={insightGame} analysis={analysis}
          decision={predictionUnavailable ? null : decision}
          opts={opts} grades={grades} tie={tie} pick={pick}
          highlightedToday={highlightedToday}
          recalculating={g._liveOddsChanged === true} showPrices={!wait}
          onSaveBet={onSaveBet}
          />
      </div>}
    </Surface>
  );
}

function OptTable({ g, opts, grades, tie, pick, highlightedToday = false,
  recalculating = false, onSaveBet }) {
  const th = "border-b border-rule2 pb-[5px] pr-2 text-left text-[12px] font-medium text-ink3";
  const td = "border-b border-rule2 py-[5px] pr-2 align-baseline";
  return (
    <table className="w-full border-collapse text-[12.5px]">
      <caption className="sr-only">프로토 배당, 배당 기반 시장확률, 검증 전 구조 AI 수치와 반영 상태</caption>
      <thead><tr>
        {/* 용지 대조용 게임번호. 화면을 보면서 실제 프로토 용지에 마킹하려면
            이 번호가 있어야 한다 — 없으면 팀 이름으로 용지를 다시 뒤져야 한다.
            프로토는 **마켓 한 줄마다** 번호가 따로 붙으므로 경기가 아니라 옵션 단위다. */}
        <th scope="col" className={`${th} text-right`}>번호</th>
        <th scope="col" className={th}>마켓 / 선택</th>
        <th scope="col" className={`${th} text-right`}>배당</th>
        <th scope="col" className={`${th} text-right`}>배당구간 적중</th>
        <th scope="col" className={`${th} model-col text-right`}>배당 기반 확률</th>
        <th scope="col" className={`${th} model-col text-right`}>구조 AI</th>
        <th scope="col" className={`${th} model-col text-right`}>시장과 차이</th>
        <th scope="col" className={th}>판정</th>
        <th scope="col" className={`${th} text-right`}>내 베팅</th>
      </tr></thead>
      <tbody>
        {opts.map((o, k) => {
          const gr = gradeOf(grades, o["배당"]);
          const t = tie[o.market + (o.label || "")];
          return (
            <tr key={k} className={highlightedToday && pick?.o === o ? "is-today-pick" : ""}>
              <td className={`${td} tnum text-right text-ink3 whitespace-nowrap`}>
                {o["게임번호"] || "–"}</td>
              <td className={td}>
                {gr && <GradeBadge grade={t ? "T" : gcls(gr.grade)}
                  title={t ? `양쪽이 같은 배당대(${gr.bin}) — 선택 보류`
                           : `배당 ${gr.bin} 실측 ${(gr.roi * 100).toFixed(1)}%`} />}
                {o.market}{o.label ? ` ${o.label}` : ""} · {o["선택"]}
                {o["적중"] === true ? " ✔" : o["적중"] === false ? " ✕" : ""}
              </td>
              {/* 실시간으로 갈아끼운 값은 점 하나로 표시한다. 산출 시점 값과
                  구분이 안 되면 "왜 아까랑 다르지" 가 된다. */}
              <td className={`${td} tnum text-right`}>
                {odds(o["배당"])}
                {o._live && <span className="ml-1 text-[12px] text-ink3"
                  aria-label="실시간 배당으로 확률 재계산 완료">실시간</span>}
              </td>
              <td className={`${td} tnum text-right text-ink3`}>
                {gr?.hit != null ? `${(gr.hit * 100).toFixed(0)}%` : "–"}</td>
              <td className={`${td} model-col tnum text-right`}>{recalculating ? "–" : pct(o["시장확률"])}</td>
              <td className={`${td} model-col tnum text-right`}
                title={o["모델확률"] == null ? "이 종목·마켓은 검증된 구조 모델 확률이 아직 없습니다." : "구조 모델이 산출한 연구 확률"}>
                {recalculating ? "–" : o["모델확률"] == null ? "미산출" : pct(o["모델확률"])}</td>
              <td className={`${td} model-col tnum text-right`}
                title={o["AI잔차"] == null ? "구조 AI 확률이 없어 시장과의 차이를 계산하지 않습니다." : "구조 AI 확률 − 시장확률"}>
                {recalculating ? "–" : o["AI잔차"] == null ? "–" : sgn(o["AI잔차"])}</td>
              <td className={`${td} text-[12px]`}>
                {recalculating && <span className="text-ink3">재계산 대기</span>}
                {pick && !pick.tie && pick.o === o && (
                  <span className="font-semibold text-signal">{
                    highlightedToday ? "관심 픽" : "비교용 예측"
                  }</span>)}
                {pick && pick.tie && (gradeOf(grades, o["배당"])?.grade === pick.g.grade) && (
                  <span className="text-ink3">동률 — 고를 근거 없음</span>)}
                {!recalculating && (!pick || (!pick.tie && pick.o !== o)) && (
                  <span className="text-ink3">{o["모델확률"] == null ? "시장 참고" : "참고"}</span>)}
              </td>
              <td className={`${td} text-right`}>
                <button type="button" className="bet-record-button" disabled={recalculating}
                  onClick={() => onSaveBet?.(g, o)}>선택 목록에 담기</button>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

const PANEL_BTN = "intel-tab";

function SourceStamp({ source }) {
  if (!source) return null;
  let updated = "";
  if (source.updatedAt) {
    const d = new Date(source.updatedAt);
    if (!Number.isNaN(d.getTime())) {
      updated = d.toLocaleString("ko-KR", {
        timeZone: "Asia/Seoul", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
      });
    }
  }
  const name = source.url ? (
    <a className="underline decoration-rule underline-offset-2 hover:text-ink"
      href={source.url} target="_blank" rel="noreferrer">{source.name}</a>
  ) : source.name;
  return <div className="source-stamp">출처 {name}{updated ? ` · KST ${updated} 확인` : ""}</div>;
}

function PitcherCard({ team, pitcher }) {
  const metrics = pitcherMetrics(pitcher);
  return (
    <div className="rounded-[7px] border border-rule2 px-2.5 py-2">
      <div className="text-[12px] text-ink3">{team}</div>
      {pitcher ? <>
        <div className="mt-0.5 flex flex-wrap items-baseline gap-1.5">
          <b className="text-[13px] text-ink">{pitcher.name}</b>
          {pitcher.stats?.period && <span className="text-[12px] text-ink3">{pitcher.stats.period}</span>}
          {pitcher.stats?.low_sample && <span className="rounded border border-dashed border-rule px-1 text-[12px] text-ink3">표본 적음</span>}
        </div>
        {metrics.length ? (
          <div className="mt-2 grid grid-cols-4 gap-x-2 gap-y-1.5 sm:grid-cols-8">
            {metrics.map(([label, value]) => (
              <div key={label}>
                <div className="text-[12px] text-ink3">{label}</div>
                <div className="tnum text-[12px] font-semibold text-ink">{value}</div>
              </div>
            ))}
          </div>
        ) : <p className="mt-1 text-[12px] text-ink3">선발 이름은 확인됐지만 개인 지표 자료는 아직 없다.</p>}
        {pitcher.stats?.fip_approx && <div className="mt-1 text-[12px] text-ink3">* FIP는 사구 자료가 없어 사구를 제외한 근사치다.</div>}
        {pitcher.stats_source && <div className="mt-1.5 text-[12px] text-ink3">{pitcher.stats_source}</div>}
      </> : <p className="mt-1 text-[12px] text-ink3">아직 선발이 발표되지 않았다.</p>}
    </div>
  );
}

function LineupTendency({ team, profile }) {
  if (!profile) return null;
  return (
    <div className="rounded-[7px] border border-rule2 px-2.5 py-2">
      <div className="text-[12px] text-ink3">{team} · 과거 라인업 성향</div>
      <div className="mt-1 text-[12px] leading-[1.7]">
        주 포메이션 <b>{profile.formation || "자료 없음"}</b>
        {profile.churn != null && <> · 직전 경기 대비 선발 교체 평균 <b className="tnum">{profile.churn}명</b></>}
        {profile.reserve != null && <> · 비주전 선발 평균 <b className="tnum">{profile.reserve}명</b></>}
      </div>
      <p className="mt-1 text-[12px] text-ink3">실제 오늘 선발 명단이 아니라 과거 {profile.n || ""}경기의 팀 성향이다.</p>
    </div>
  );
}

function ActualLineup({ team, players }) {
  if (!players?.length) return null;
  return <div className="rounded-[7px] border border-rule2 px-2.5 py-2">
    <div className="text-[12px] text-ink3">{team} · 발표 라인업</div>
    <ol className="mt-1 grid grid-cols-2 gap-x-2 text-[12px] leading-[1.7]">
      {players.map((p, i) => <li key={`${p.name}-${i}`} className="truncate">
        <span className="tnum mr-1 text-ink3">{p.order || i + 1}</span>
        <b className="font-medium text-ink">{p.name}</b>
        {p.position && <span className="ml-1 text-[12px] text-ink3">{p.position}</span>}
        {p.stats && <span className="ml-1 text-[12px] text-ink3">
          · {p.stats.apps ?? "-"}경기 {p.stats.goals ?? 0}골 {p.stats.assists ?? 0}도움
        </span>}
      </li>)}
    </ol>
  </div>;
}

function formatBaseballRate(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(3).replace(/^0/, "") : "-";
}

function BaseballLineup({ team, players, referenceDate, lineupState }) {
  if (!players?.length) return null;
  const official = lineupState === "official_today";
  const subtitle = official ? `${referenceDate ? `${referenceDate.replaceAll("-", ".")} · ` : ""}오늘 공식 선발 타순`
    : (referenceDate ? `${referenceDate.replaceAll("-", ".")} 공식 선발 타순 기준 예상` : "예상 라인업");
  return <div className="rounded-[7px] border border-rule2 px-2.5 py-2">
    <div className="text-[12px] text-ink3">{team} · {subtitle}</div>
    <ol className="mt-1 space-y-1.5">
      {players.map((p, i) => {
        const stats = p.stats || null;
        const last = p.last_game || null;
        return <li key={`${p.player_id || p.name}-${i}`} className="text-[12px] leading-[1.45]">
          <div className="flex items-baseline gap-1">
            <span className="tnum w-3 text-ink3">{p.order || i + 1}</span>
            {p.profile_url ? <a href={p.profile_url} target="_blank" rel="noreferrer" className="font-medium text-ink underline decoration-rule2 underline-offset-2 hover:decoration-ink">{p.name}</a> : <b className="font-medium text-ink">{p.name}</b>}
            {p.position && <span className="text-[12px] text-ink3">{p.position}</span>}
          </div>
          {stats && <div className="tnum ml-4 text-[12px] text-ink3">
            시즌 타율 {formatBaseballRate(stats.avg)} · {stats.home_runs ?? 0}홈런 · {stats.rbi ?? 0}타점 · OPS {formatBaseballRate(stats.ops)}
          </div>}
          {!official && last && <div className="tnum ml-4 text-[12px] text-ink3">
            기준 경기 {last.at_bats ?? "-"}타수 {last.hits ?? "-"}안타 · {last.rbi ?? 0}타점
          </div>}
        </li>;
      })}
    </ol>
  </div>;
}

function FootballKeyPlayers({ team, players }) {
  if (!players?.length) return null;
  return <div className="rounded-[7px] border border-rule2 px-2.5 py-2">
    <div className="text-[12px] text-ink3">{team} · 현재 시즌 핵심 선수</div>
    <ul className="mt-1 space-y-1.5">
      {players.slice(0, 5).map((p, i) => <li key={`${p.player_id || p.name}-${i}`} className="text-[12px]">
        <div className="flex items-baseline gap-1">
          <b className="text-ink">{p.name}</b>
          {p.position && <span className="text-[12px] text-ink3">{p.position}</span>}
        </div>
        <div className="tnum text-[12px] text-ink3">
          {p.apps != null && <span>{p.apps}경기</span>}
          {p.starts != null && <span> · 선발 {p.starts}</span>}
          {p.goals != null && <span> · {p.goals}골</span>}
          {p.assists != null && <span> · {p.assists}도움</span>}
          {p.xg != null && <span> · xG {p.xg}</span>}
          {p.xa != null && <span> · xA {p.xa}</span>}
        </div>
      </li>)}
    </ul>
    <p className="mt-1.5 text-[12px] text-ink3">실제 오늘 선발이 아니라 공식 시즌 기록의 공격 기여 상위 선수다.</p>
  </div>;
}

function CourtRoster({ team, players }) {
  return <div className="rounded-[7px] border border-rule2 px-2.5 py-2">
    <div className="text-[12px] text-ink3">{team} · 등록/최근 대표 명단</div>
    {players?.length ? <ul className="mt-1 grid grid-cols-2 gap-x-2 text-[12px] leading-[1.7]">
      {players.map((p, i) => <li key={`${p.player_id || p.name}-${i}`} className="truncate">
        {p.number != null && p.number !== "" && <span className="tnum mr-1 text-ink3">#{p.number}</span>}
        <b className="font-medium text-ink">{p.name}</b>
        {p.position && <span className="ml-1 text-[12px] text-ink3">{p.position}</span>}
        {p.club && <span className="ml-1 text-[12px] text-ink3">· {p.club}</span>}
      </li>)}
    </ul> : <p className="mt-1 text-[12px] text-ink3">이 팀의 최종 명단은 아직 공개되지 않았다.</p>}
  </div>;
}

function CourtKeyPlayers({ team, players, sport }) {
  return <div className="rounded-[7px] border border-rule2 px-2.5 py-2">
    <div className="text-[12px] text-ink3">{team} · 공식 기록 상위 선수</div>
    {players?.length ? <ul className="mt-1 space-y-1.5">
      {players.slice(0, 5).map((p, i) => {
        const metrics = sport === "bk"
          ? [["경기", p.games], ["득점", p.points], ["리바운드", p.rebounds], ["도움", p.assists], ["효율", p.efficiency], ["3P%", p.three_pct]]
          : [["순위", p.rank], ["득점", p.points], ["공격", p.attacks], ["블로킹", p.blocks], ["서브", p.serves], ["공격%", p.attack_pct]];
        return <li key={`${p.player_id || p.name}-${i}`} className="text-[12px]">
          <div className="flex items-baseline gap-1">
            <b className="text-ink">{p.name}</b>
            {p.position && <span className="text-[12px] text-ink3">{p.position}</span>}
          </div>
          <div className="tnum text-[12px] text-ink3">
            {metrics.filter(([, value]) => value != null).map(([label, value], j) =>
              <span key={label}>{j ? " · " : ""}{label} {value}</span>)}
          </div>
        </li>;
      })}
    </ul> : <p className="mt-1 text-[12px] text-ink3">이 팀의 선수 기록 자료가 아직 연결되지 않았다.</p>}
  </div>;
}

function CourtPlayersPanel({ g }) {
  const info = g["선발"] || {};
  const rosters = info.rosters || {};
  const key = info.key_players || {};
  const hasRoster = !!(rosters.home?.length || rosters.away?.length);
  const hasKey = !!(key.home?.length || key.away?.length);
  return <>
    <div className="mb-2 rounded-[7px] border border-rule2 bg-paper2 px-2.5 py-2 text-[12px] leading-[1.6] text-ink3">
      <b className="text-ink">{info.roster_status?.label || info.coverage?.label || "공식 선수 자료원 미연결"}</b>
      {info.roster_status?.label && info.coverage?.label && <span> · {info.coverage.label}</span>}
    </div>
    {hasRoster && <>
      <div className="mb-1 text-[12px] font-semibold text-ink3">선수 명단</div>
      <div className="grid gap-2 sm:grid-cols-2">
        <CourtRoster team={g.home} players={rosters.home} />
        <CourtRoster team={g.away} players={rosters.away} />
      </div>
    </>}
    {hasKey && <>
      <div className="mb-1 mt-2 text-[12px] font-semibold text-ink3">선수 기록</div>
      <div className="grid gap-2 sm:grid-cols-2">
        <CourtKeyPlayers team={g.home} players={key.home} sport={g.sport} />
        <CourtKeyPlayers team={g.away} players={key.away} sport={g.sport} />
      </div>
    </>}
    {!hasRoster && !hasKey && <p className="text-[12px] text-ink3">
      {info.coverage?.label || "이 대회의 공식 선수·명단 자료 경로가 아직 연결되지 않았다."}
    </p>}
    <p className="mt-2 text-[12px] leading-[1.6] text-ink3">
      등록 명단과 최근 대표 명단은 실제 당일 선발·출전 확정이나 부상 보고서가 아니다.
    </p>
  </>;
}

function PlayersPanel({ g }) {
  if (g.sport === "bs") {
    const info = g.baseball_current || g["선발"] || {};
    const displayGame = { ...g, "선발": info };
    const lineups = info.lineups || {};
    const status = info.lineup_status || {};
    const sideStates = status.side_states || {};
    const projected = status.official_today !== true;
    const references = status.reference_dates || {};
    return <>
      <div className="grid gap-2 sm:grid-cols-2">
        <PitcherCard team={g.home} pitcher={starterFor(displayGame, "home")} />
        <PitcherCard team={g.away} pitcher={starterFor(displayGame, "away")} />
      </div>
      {g.baseball_current && <p className="mt-2 text-[12px] text-ink3">현재 수집 정보 · 동결된 사전 픽과 별도이며 확률 가산은 검증 전입니다.</p>}
      {(lineups.home?.length || lineups.away?.length) ? <>
        <div className="mb-1 mt-2 text-[12px] font-semibold text-ink3">{status.label || (projected ? "최근 공식 경기 기반 예상 타순" : "오늘 공식 선발 타순")}</div>
        <div className="grid gap-2 sm:grid-cols-2">
          <BaseballLineup
            team={g.home} players={lineups.home}
            referenceDate={references.home} lineupState={sideStates.home}
          />
          <BaseballLineup
            team={g.away} players={lineups.away}
            referenceDate={references.away} lineupState={sideStates.away}
          />
        </div>
        {projected && <p className="mt-1.5 text-[12px] leading-[1.55] text-ink3">
          {status.caveat || "오늘 실제 발표 라인업이 아니며, 선발 발표 시 교체될 수 있다."}
        </p>}
      </> : <p className="mt-2 text-[12px] text-ink3">{status.caveat || "타자 선발 명단의 발표·수집 상태를 확인 중입니다."}</p>}
    </>;
  }
  if (["bk", "vl"].includes(g.sport)) return <CourtPlayersPanel g={g} />;
  const info = g["선발"] || {};
  const actual = info.lineups || {};
  const key = info.key_players || {};
  const formations = info.formations || {};
  const status = info.lineup_status || {};
  const lp = g["라인업"] || {};
  const expected = status.expected_at ? new Date(status.expected_at).toLocaleString("ko-KR", {
    timeZone: "Asia/Seoul", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  }) : null;
  const hasActual = !!(actual.home?.length || actual.away?.length);
  const hasKey = !!(key.home?.length || key.away?.length);
  const hasTendency = !!(lp.home || lp.away);
  return <>
    {hasActual ? <>
      <div className="mb-1 text-[12px] font-semibold text-ink3">실제 발표 선발 명단</div>
      <div className="grid gap-2 sm:grid-cols-2">
        <ActualLineup team={`${g.home}${formations.home ? ` · ${formations.home}` : ""}`} players={actual.home} />
        <ActualLineup team={`${g.away}${formations.away ? ` · ${formations.away}` : ""}`} players={actual.away} />
      </div>
    </> : <p className="text-[12px] text-ink3">
      {info.source ? `실제 선발 명단 발표 전${expected ? ` · 통상 ${expected} 전후 확인` : ""}` : "이 리그의 선수·라인업 자료 경로가 아직 연결되지 않았다."}
    </p>}
    {hasKey && <>
      <div className="mb-1 mt-2 text-[12px] font-semibold text-ink3">시즌 핵심 선수 기록</div>
      <div className="grid gap-2 sm:grid-cols-2">
        <FootballKeyPlayers team={g.home} players={key.home} />
        <FootballKeyPlayers team={g.away} players={key.away} />
      </div>
    </>}
    {hasTendency && <div className="mt-2 grid gap-2 sm:grid-cols-2">
      <LineupTendency team={g.home} profile={lp.home} />
      <LineupTendency team={g.away} profile={lp.away} />
    </div>}
  </>;
}
function OfficialRecord({ record, sport }) {
  const rank = record.rank ? `${record.rank}위 · ` : "";
  const wl = record.wins != null || record.losses != null
    ? `${record.wins ?? 0}승${record.draws != null ? ` ${record.draws}무` : ""} ${record.losses ?? 0}패`
    : "경기 기록 확인 중";
  return <div className="mt-1.5 border-t border-rule2 pt-1.5 text-[12px] leading-[1.65] text-ink3">
    공식 현재 성적 <b className="tnum text-ink">{rank}{wl}</b>
    {sport === "sc" && <>
      {record.goals_per_game != null && <span> · 평균 {record.goals_per_game}득점/{record.conceded_per_game}실점</span>}
      {record.xg != null && <span> · xG {record.xg}{record.xga != null ? `/xGA ${record.xga}` : ""}</span>}
    </>}
    {sport === "bs" && record.pct != null && <span> · 승률 {(record.pct * 100).toFixed(1)}%</span>}
    {sport === "bk" && <>
      {record.points_per_game != null && <span> · 평균 {record.points_per_game}득점{record.conceded_per_game != null ? `/${record.conceded_per_game}실점` : ""}</span>}
      {record.rebounds_per_game != null && <span> · 리바운드 {record.rebounds_per_game}</span>}
      {record.assists_per_game != null && <span> · 도움 {record.assists_per_game}</span>}
      {record.fg_pct != null && <span> · FG {record.fg_pct}%</span>}
      {record.three_pct != null && <span> · 3P {record.three_pct}%</span>}
      {record.turnovers_per_game != null && <span> · 턴오버 {record.turnovers_per_game}</span>}
    </>}
    {sport === "vl" && <>
      {record.table_points != null && <span> · 승점 {record.table_points}</span>}
      {record.set_ratio != null && <span> · 세트비 {record.set_ratio}</span>}
      {record.point_ratio != null && <span> · 점수비 {record.point_ratio}</span>}
      {record.attack_pct != null && <span> · 공격 {record.attack_pct}%</span>}
      {record.blocks_per_set != null && <span> · 블로킹/세트 {record.blocks_per_set}</span>}
      {record.serves_per_set != null && <span> · 서브/세트 {record.serves_per_set}</span>}
      {record.receive_efficiency != null && <span> · 리시브 {record.receive_efficiency}%</span>}
    </>}
  </div>;
}

function TeamFormCard({ team, form, status, record, sport }) {
  const missingText = {
    missing_db_history: "조회 시점 이전에 확인된 경기 결과가 DB에 없다.",
    team_unmapped: "DB 경기 기록에서 이 팀을 연결하지 못했다.",
    no_season_sample: "이 팀의 해당 리그·시즌 경기 기록이 없다.",
  }[status] || "최근 경기 기록이 아직 제공되지 않았다.";
  return (
    <div className="rounded-[7px] border border-rule2 px-2.5 py-2">
      <div className="text-[12px] text-ink3">{team}</div>
      {form ? <>
        <div className="mt-0.5 text-[12px] font-semibold text-ink">{form.last10 || formLine(form)}</div>
        <div className="mt-1 text-[12px] leading-[1.7] text-ink2">
          시즌 {form.w}승 {form.d ? `${form.d}무 ` : ""}{form.l}패
          {form.streak ? ` · ${form.streak}` : ""}
          {form.home ? ` · 홈 ${form.home}` : ""}{form.away ? ` · 원정 ${form.away}` : ""}
          {form.avg_scored != null ? ` · 평균 ${form.avg_scored}득점/${form.avg_conceded}실점` : ""}
        </div>
      </> : <p className="mt-1 text-[12px] text-ink3">{missingText}</p>}
      {record && Object.keys(record).length > 0 && <OfficialRecord record={record} sport={sport} />}
    </div>
  );
}
function TeamsPanel({ g }) {
  const profiles = g["선발"]?.team_profiles || {};
  const forms = g.team_form_display || g;
  return <>
    <div className="grid gap-2 sm:grid-cols-2">
      {[['home', g.home, forms.form_home], ['away', g.away, forms.form_away]].map(([side, team, form]) =>
        <div key={side}>
          <TeamFormCard team={team} form={form} status={forms[`form_${side}_status`]} record={teamRecordFor(g, side)} sport={g.sport} />
          {!!profiles[side]?.characteristics?.length && <div className="mt-1 rounded-[7px] border border-rule2 bg-paper2 px-2.5 py-2 text-[12px] leading-[1.7] text-ink2">
            <b className="text-ink">{team} 특징</b> · {profiles[side].characteristics.join(" · ")}
          </div>}
        </div>)}
    </div>
    {forms.h2h && <div className="mt-2 rounded-[7px] border border-rule2 px-2.5 py-2 text-[12px] text-ink2">
      <span className="mr-1 text-[12px] text-ink3">맞대결</span>{forms.h2h}
    </div>}
  </>;
}

function AvailabilityTeam({ team, rows, connected, emptyText }) {
  return (
    <div className="rounded-[7px] border border-rule2 px-2.5 py-2">
      <div className="text-[12px] text-ink3">{team}</div>
      {rows.length ? <ul className="mt-1 space-y-1">
        {rows.map((x, i) => <li key={`${x.name}-${i}`} className="text-[12px]">
          <b className="text-ink">{x.name}</b>
          <span className="text-ink3"> · {x.reason_label || "사유 미확인"} · {x.status || "출전 불가"}{x.position ? ` · ${x.position}` : ""}</span>
          {x.impact_label && <span className="ml-1 rounded border border-rule px-1 text-[12px] text-ink3">예상 영향 {x.impact_label}</span>}
        </li>)}
      </ul> : <p className="mt-1 text-[12px] text-ink3">
        {connected ? (emptyText || "공식 명단에서 부상 상태로 표시된 선수가 없다.") : "부상·출전 상태 자료가 아직 연결되지 않았다."}
      </p>}
    </div>
  );
}

function AvailabilityPanel({ g }) {
  const info = g["선발"] || {};
  const un = info.unavailable;
  const state = info.lineup_status?.state;
  const actual = info.lineups || {};
  const hasActual = g.sport === "bs" ? info.lineup_status?.official_today === true : !!(actual.home?.length || actual.away?.length);
  const court = ["bk", "vl"].includes(g.sport);
  const rosterState = info.roster_status?.state;
  const courtConnected = ["official_competition_roster", "official_roster_partial", "official_player_stats", "recent_international_roster", "season_stats"].includes(rosterState);
  const connected = court ? true
    : g.sport === "sc" ? state === "announced"
      : !!un && Object.hasOwn(un, "home") && Object.hasOwn(un, "away");
  const emptyText = court
    ? (courtConnected
      ? "선수 자료는 연결됐지만 별도의 당일 부상·출전 확정 자료는 아니다."
      : (info.coverage?.label || "공식 부상·출전 상태 자료원이 아직 연결되지 않았다."))
    : g.sport === "sc" ? "시즌 핵심 선수들이 모두 선발 명단에 포함됐다." : null;
  const impact = info.availability_summary;
  const burdenLabel = (value) => value >= .6 ? "큼" : value >= .25 ? "중간" : value > 0 ? "작음" : "없음";
  return <>
    {impact && (impact.home_burden > 0 || impact.away_burden > 0) && <div className="mb-2 rounded-[7px] border border-rule2 px-2.5 py-2 text-[12px] leading-[1.7] text-ink2">
      명단 변수 예상 영향 · <b>{g.home} {burdenLabel(impact.home_burden)}</b> · <b>{g.away} {burdenLabel(impact.away_burden)}</b>
      <p className="mt-1 text-[12px] text-ink3">선수 비중·결장 가능성·대체 수준·출처 신뢰도를 함께 본 진단값이다. 과거 검증 전이라 승률에는 직접 더하지 않는다.</p>
    </div>}
    <div className="grid gap-2 sm:grid-cols-2">
      <AvailabilityTeam team={g.home} rows={unavailableFor(g, "home")} connected={connected} emptyText={emptyText} />
      <AvailabilityTeam team={g.away} rows={unavailableFor(g, "away")} connected={connected} emptyText={emptyText} />
    </div>
    {!hasActual && <p className="mt-2 text-[12px] leading-[1.6] text-ink3">
      {court
        ? "등록/최근 명단은 실제 당일 선발이나 부상 보고서가 아니다. 경기 직전 공식 출전 명단을 별도로 확인한다."
        : g.sport === "sc" ? "실제 선발 명단 발표 전에는 결장·벤치 여부를 단정하지 않는다."
          : "실제 경기 선발 명단은 보통 시작 직전에 확정된다."}
    </p>}
  </>;
}

function ContextEvidence({ g, pick }) {
  const evidence = g["경기근거"] || null;
  const direct = directPickReason(pick);
  const sections = [
    ["경기 내부", evidence?.internal || []],
    ["경기 외부", evidence?.external || []],
    ["공개 픽 흐름", evidence?.crowd || []],
  ].filter(([, rows]) => rows.length);
  const commentary = String(g["근거해설"] || "").trim();
  if (!direct && !sections.length && !commentary && !evidence?.limitations?.length) return null;
  return <div className="mt-3 border-t border-rule2 pt-3 text-[12px] leading-[1.7] text-ink2">
    {direct && <div className="rounded-[7px] border border-rule bg-panel px-3 py-2.5">
      <div className="mb-0.5 text-[12px] font-semibold tracking-[.04em] text-ink3">왜 이 픽인가</div>
      <div className="text-ink">{direct}</div>
    </div>}
    {!!sections.length && <div className="mt-2 grid gap-2 [grid-template-columns:repeat(auto-fit,minmax(210px,1fr))]">
      {sections.map(([title, rows]) => <div key={title} className="rounded-[7px] border border-rule2 px-2.5 py-2">
        <div className="mb-1 text-[12px] font-semibold tracking-[.04em] text-ink3">{title}</div>
        {rows.map((row, index) => <div key={`${row.kind || title}-${index}`} className="mb-1 last:mb-0">
          {row.text}{row.source && <span className="ml-1 text-[12px] text-ink3">({row.source})</span>}
        </div>)}
      </div>)}
    </div>}
    {commentary && <div className="mt-2 rounded-[7px] border border-rule2 px-2.5 py-2">
      <span className="mr-1.5 rounded border border-rule px-1.5 py-0.5 text-[12px] text-ink3">
        {commentaryMethod(g["근거해설방식"])}
      </span>
      {commentary}
    </div>}
    {!!evidence?.limitations?.length && <div className="mt-1.5 text-[12px] text-ink3">
      검증 메모 · {evidence.limitations.join(" · ")}
    </div>}
  </div>;
}

const marketTime = (value) => value ? new Date(value).toLocaleString("ko-KR", {
  timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
}) + " KST" : null;

export function RecordedMarketOffers({ offers, hasOptions = false, waiting = false }) {
  return <section aria-label="상품과 배당">
    <p className="mb-3 text-[12px] leading-6 text-ink3">
      상품별 가격의 출처와 확인 상태를 구분합니다. 현재 판매 여부와 정확한 정산 기준은 공식 발매처에서 확인하세요.
    </p>
    {!offers.length && <p role="status" className="text-[12px] text-ink3">{hasOptions
      ? "상품 정보가 불완전하거나 서로 충돌해 배당 표시를 보류했습니다."
      : waiting ? "상품 자료를 확인 중입니다. 미발매인지 수집 지연인지는 확인되지 않았습니다."
        : "표시할 상품 자료가 없습니다. 미발매인지 수집 지연인지는 확인되지 않았습니다."}</p>}
    <div className="grid gap-2">
      {offers.map((offer) => <section key={offer.gameNo} className="rounded border border-rule2 px-3 py-2">
        <h4 className="m-0 text-[12px] font-semibold text-ink">{offer.gameNo} · {offer.market}{offer.label ? ` ${offer.label}` : ""}</h4>
        <p className="my-1 text-[12px] text-ink3">{offer.period ? `기간 ${offer.period} · ` : ""}{offer.settlementScope ? `정산 ${offer.settlementScope}` : "정산 범위 미확인"}</p>
        <ul className="m-0 list-none p-0 text-[12px]">
          {offer.selections.map((selection) => <li key={selection.name} className="py-1">
            {selection.name} <b className="tnum">{selection.odds.toFixed(2)}</b>{" · "}
            <span className="text-[12px] text-ink3">{selection.provenance.kind === "ledger_pick"
              ? `사전 픽 원장과 일치 · 원장 기록 ${marketTime(selection.provenance.at)}`
              : selection.provenance.kind === "overlay_unverified"
                ? `배당 자료 반영 · 이전 배당 이월 가능 · 개별 가격 관측 시각 미확인 · 원장 확인 대기 · 배당 문서 생성 ${marketTime(selection.provenance.documentGeneratedAt) || "시각 미확인"}`
                : "저장된 경기 자료 · 원장 일치 여부 미확인"}</span>
          </li>)}
        </ul>
      </section>)}
    </div>
  </section>;
}

function MatchInsight({ g, analysis, decision, opts, grades, tie, pick,
  highlightedToday = false, recalculating = false, showPrices = false, onSaveBet }) {
  const txt = displayCommentary(g);
  const tabs = infoTabs(g, txt);
  const offers = recordedMarketOffers(opts, g);
  tabs.splice(Math.min(1, tabs.length), 0, { id: "markets", label: "상품·배당" });
  if (showPrices && !tabs.some((tab) => tab.id === "evidence")) {
    tabs.push({ id: "evidence", label: "픽 근거·수식" });
  }
  const [active, setActive] = useState(tabs[0]?.id || "summary");
  if (!tabs.length) return null;
  const current = tabs.some((x) => x.id === active) ? active : tabs[0]?.id;
  const source = sourceFor(g);
  const uid = String(g.event_id || `${g.round}-${g.home}-${g.away}`).replace(/[^a-zA-Z0-9_-]/g, "-");
  const tabId = (id) => `tab-${uid}-${id}`;
  const panelId = `panel-${uid}`;
  const onTabKeyDown = (event, index) => {
    const keys = ["ArrowLeft", "ArrowRight", "Home", "End"];
    if (!keys.includes(event.key)) return;
    event.preventDefault();
    let next = index;
    if (event.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
    if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
    if (event.key === "Home") next = 0;
    if (event.key === "End") next = tabs.length - 1;
    setActive(tabs[next].id);
    event.currentTarget.parentElement?.querySelectorAll('[role="tab"]')?.[next]?.focus();
  };
  return (
    <div className="intel-panel">
      <div className="intel-tabs" role="tablist" aria-label={`${g.home} 대 ${g.away} 경기 정보`}>
        {tabs.map((tab, index) => <button key={tab.id} type="button" role="tab"
          id={tabId(tab.id)} aria-controls={panelId}
          aria-selected={current === tab.id}
          tabIndex={current === tab.id ? 0 : -1}
          className={`${PANEL_BTN} ${current === tab.id
            ? "is-active" : ""}`}
          onKeyDown={(event) => onTabKeyDown(event, index)}
          onClick={() => setActive(tab.id)}>{tab.label}</button>)}
      </div>
      <div className="intel-content" role="tabpanel" id={panelId}
        aria-labelledby={tabId(current)} tabIndex={0}>
        {current === "summary" && <>
          {analysis
            ? <PredictionPanel analysis={analysis} scoreForecast={scoreForecastForView(g)} />
            : <p className="m-0 text-[12px] text-ink3">{txt || "경기 자료를 확인 중입니다."}</p>}
          <div className="mt-3 border-t border-rule2 pt-3"><TeamsPanel g={g} /></div>
        </>}
        {current === "markets" && <RecordedMarketOffers offers={offers} hasOptions={Boolean(opts?.length)} waiting={!showPrices} />}
        {current === "players" && <>
          <PlayersPanel g={g} />
          <div className="mt-3 border-t border-rule2 pt-3"><AvailabilityPanel g={g} /></div>
        </>}
        {current === "evidence" && <>
          {decision
            ? <AiDecisionPath decision={decision} />
            : <p className="m-0 text-[12px] text-ink3">경기 전 판정 스냅샷이 아직 없습니다.</p>}
          <ContextEvidence g={g} pick={pick} />
          {showPrices && <div className="show-model mt-3 overflow-x-auto border-t border-rule2 pt-3">
            <OptTable g={g} opts={opts} grades={grades} tie={tie} pick={pick}
              highlightedToday={highlightedToday}
              recalculating={recalculating} onSaveBet={onSaveBet} />
          </div>}
        </>}
      </div>
      {current === "players" && <SourceStamp source={source} />}
    </div>
  );
}
