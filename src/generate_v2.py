"""전 마켓 경기 자료와 시장 기준 선택을 생성한다.

기존 generate_picks.py 의 한계
------------------------------
승패(2-way)만 봤다. 그건 프로토 물량의 24%다.
그리고 승패 확률만으론 **"근소 우위"를 표현할 방법이 없다.**

이 버전은 스코어 분포에서 전 마켓 연구값을 계산하되 운영 선택과 분리한다.

    P(홈=i, 원정=j)
      → 승패 · 승무패 · 언더오버(라인별) · 핸디캡(라인별) · 승①패
      → 연구값은 shadow 로만 저장
      → 운영값은 Shin 시장확률로 복귀

운영 원칙
---------
검증되지 않은 득점분포 모델이 선택이나 확률을 바꾸지 못하게 한다. 자동 선택은
홀짝·시장 역배는 기본 추천에서 제외한다. 배당 상한은 없으며 1.50 경계는 수익폭을 알리는
표시 라벨일 뿐 선택 우선순위가 아니며, 유효 후보 중 최종 적중확률을 먼저 본다.
역배의 가격·시장확률·검증 전 모델 괴리 관문은 연구용 관찰 신호로만 저장하고
시간순 외부검증을 통과하기 전에는 운영 선택을 뒤집지 않는다.
모델값은 사이트의 AI 연구 탭에서만 보이며 최종 확률 기여는 항상 0%p다.

용어
----
사이트에 나가는 값은 전부 쉬운 말로 바꾼다.
    EV        → 예상 손익
    devig     → (표시하지 않음)
    이상치 의심 → 계산 신뢰 낮음
"""
from __future__ import annotations

import json
import re
import sys
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bets import SEL_NAMES, winner_index                            # noqa: E402
from ai_decision import (build_decision_snapshot, choose_market_reference, # noqa: E402
                         annotate_options, decision_manifest, event_id)
from commentary import josa, make_preview, make_short               # noqa: E402
import commentary_llm                                               # noqa: E402
from features import season_key                                     # noqa: E402
from recommendation_context import (ContextStore,                   # noqa: E402
                                    narrative as context_narrative)
from enrich_picks_context import enrich as enrich_existing          # noqa: E402
from player_commentary import with_player_context                    # noqa: E402
from devig import market_probabilities                              # noqa: E402
from player_info import (collect as collect_player_info, game_index, # noqa: E402
                         match_game)
from pitcher_form import (ARTIFACT as STARTER_XFIP_ARTIFACT,        # noqa: E402
                          StarterForm, apply_xfip_lambda_adjust,
                          load_starter_boxscores)
from player_name_localizer import localize_player_names             # noqa: E402
from prediction_ledger import (LedgerConflictError, LedgerCorruptionError,  # noqa: E402
                               PredictionLedgerError)
from prediction_performance import performance_index
from prediction_runtime import (PredictionRuntime, attach_score_forecast,  # noqa: E402
                                kickoff_utc, tally_prediction_records)
from runtime_db import (RuntimeDatabase, database_enabled, load_artifact,
                        load_document, persist_artifact, read_frame) # noqa: E402
from game_dedup import deduplicate_game_sections                     # noqa: E402
from team_form import (build_forms, form_for_game, h2h_text,        # noqa: E402
                       load_history)
from score_dist import (p_handicap, p_margin_band, p_odd,           # noqa: E402
                        p_one_run, p_over, p_win)
from score_scenarios import (ScoreForecastError, get_sport_contract,  # noqa: E402
                             probability_matrix_from_lambdas)


def _safe_matrix(sport, lam_home, lam_away):
    """스코어 확률 행렬. λ가 이상해 질량이 안 나오면 None(모델 없음으로 처리)."""
    try:
        return probability_matrix_from_lambdas(sport, lam_home, lam_away)
    except (ScoreForecastError, TypeError, ValueError):
        return None
from snapshot import (UNPLAYED, _fetch, find_live_rounds,
                      probe_latest_round)                           # noqa: E402
from wisetoto import CACHE, _session                                # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PROC = ROOT / "data" / "processed"
# ⚠️ GitHub Pages 가 서빙하는 건 `docs/` 다. `web/` 에 쓰면 만들어도 사이트에
#    안 나온다 — 전 마켓 픽이 여태 화면에 없던 이유가 이것이었다.
OUT = ROOT / "docs" / "data"
PREDICTION_LEDGER = ROOT / "data" / "raw" / "prediction_ledger" / "pregame.jsonl"
PROBABILITY_ARTIFACT = ROOT / "data" / "models" / "probability_pipeline_v1.json"

WINDOW = 20
_LINE = re.compile(r"([-+]?\d+\.?\d*)")
_GAME_TIME = re.compile(r"(\d{2})\.(\d{2}).*?(\d{2}):(\d{2})")

def clean(x: str) -> str:
    """팀명 옆에 붙은 숫자를 벗긴다.

    🔴 **소수점을 빠뜨리면 안 된다.** 원래 `-?\\d+` 였는데 핸디캡 행의
       "세이부 5.5"·"한신 -0.5" 를 못 벗겨서 팀명이 그대로 남았다.
       경기 키가 `리그|홈|원정|날짜` 라서 **핸디캡 마켓이 별개 경기로 쪼개졌고**,
       사이트 484경기 중 **162건(33%)이 유령**이었다.
       (`matches.py` 맨 위의 "두산 12" 함정과 같은 부류다 — 팀명에 숫자가 붙는데
        정규화를 부분만 하면 조용히 행이 갈린다.)
    """
    s = re.sub(r"^\s*-?\d+(?:\.\d+)?\s+", "", str(x).strip())
    return re.sub(r"\s+-?\d+(?:\.\d+)?\s*$", "", s).strip()


def _game_datetime(game: dict) -> pd.Timestamp | None:
    match = _GAME_TIME.search(str(game.get("date") or ""))
    if not match:
        return None
    month, day, hour, minute = map(int, match.groups())
    year = int(game.get("year") or datetime.now().year)
    if int(game.get("round") or 0) == 1 and month == 12:
        year -= 1
    try:
        return pd.Timestamp(year=year, month=month, day=day, hour=hour, minute=minute)
    except ValueError:
        return None


def _load_probability_artifact(path: Path | None = None) -> dict | None:
    """Load an optional artifact; any malformed artifact fails closed to market."""

    path = path or PROBABILITY_ARTIFACT
    try:
        artifact = load_document("model_probability_pipeline_v1", path)
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError, TypeError) as exc:
        print(f"확률 artifact 읽기 실패 — 시장 기준 유지: {type(exc).__name__} {exc}")
        return None
    return artifact if isinstance(artifact, dict) else None


# 점수를 믿을 수 있는 마켓 — 아래 참조
SCORE_OK = ("승패", "승무패", "승①패", "승⑤패")


def score_of(home: str, away: str, family: str) -> list | None:
    """`home`/`away` 문자열에 박혀 있는 **실제 점수**를 꺼낸다.

    아카이브는 정산된 경기의 팀명 옆에 점수를 붙여 준다 —
        home "야쿠르트 5" · away "3 히로카프"  →  5:3

    🔴 **핸디캡 행에서 꺼내면 안 된다.** 거기 홈 숫자는 핸디를 더한 **보정 점수**다.
       같은 경기의 실측:
           승패      "주니치 3"   / "2 요코베이"   → 3:2  (진짜)
           핸디캡+2.5 "주니치 5.5" / "2 요코베이"   → 5.5:2 (3+2.5, 가짜)
       언더오버·홀짝 행에는 숫자가 아예 없다.
       그래서 `SCORE_OK` 마켓에서만 꺼낸다.
    """
    if family not in SCORE_OK:
        return None
    h = re.search(r"\s+(\d+)\s*$", str(home))
    a = re.match(r"^\s*(\d+)\s+", str(away))
    if not (h and a):
        return None
    return [int(h.group(1)), int(a.group(1))]


def shot_form() -> dict:
    """팀별 최근 슈팅 폼 — **배당 시점에 아는 과거 정보**다.

    ⚠️ 우위로는 못 쓴다. 시장 확률 위에 얹으면 오히려 나빠진다
       (검증 114경기: 시장 0.20362 → +유효슈팅차 0.24545).
       다만 **과정지표가 결과지표보다는 낫다**는 건 재현됐다
       (유효슈팅 0.24545 < 득실차 0.25423). 경기 내용으로는 쓸 값이다.
    """
    f = ROOT / "data" / "raw" / "detail" / "kleague_shots_2023_2026.json"
    try:
        raw = load_document("detail_kleague_shots", f)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    from collections import deque as _dq
    sf: dict = defaultdict(lambda: _dq(maxlen=10))
    sa: dict = defaultdict(lambda: _dq(maxlen=10))
    gf: dict = defaultdict(lambda: _dq(maxlen=10))
    for g in sorted(raw.values(), key=lambda x: x["date"]):
        d = g.get("data") or {}
        H, A = d.get("home") or {}, d.get("away") or {}
        if H.get("sog") is None or A.get("sog") is None:
            continue
        for team, me, op in ((g["home"], H, A), (g["away"], A, H)):
            sf[team].append(me["sog"]); sa[team].append(op["sog"]); gf[team].append(me["goals"])
    out = {}
    for t, v in sf.items():
        if len(v) < 5:
            continue
        s_for, s_ag = float(np.mean(v)), float(np.mean(sa[t]))
        g_for = float(np.mean(gf[t]))
        out[str(t)] = {
            "sog": round(s_for, 1), "sog_a": round(s_ag, 1),
            # 결정력 — 유효슈팅 대비 실제 득점. 낮으면 '만들고도 못 넣는다'
            "conv": round(g_for / s_for, 3) if s_for else None,
        }
    return out


# 리그 등급 — 국내 축구만. 그 해 가장 많이 뛴 리그가 그 팀의 등급이다.
TIER = {"K리그1": 1, "K리그2": 2}
# 이종등급 대결에서 상위등급이 실제로 앞서는 폭.
# 실측 42경기: +0.500골 · 95%CI [+0.167, +0.857] · p(≤0)=0.002 · 3년 모두 양수.
# (동일등급 홈 이점 +0.125골과 비교하면 4배다)
TIER_EDGE = 0.50

# 한 회차에 며칠 뒤 경기까지 1,000건 넘게 들어 있으면(예: 회차 105 = 4일치 1,076경기)
# 매 주기 그걸 전부 처리하다 발행이 못 끝난다. 오늘·내일 위주로만 만든다.
# (그보다 뒤 경기는 다음 주기에 날짜가 가까워지면 들어온다.)
PUBLISH_HORIZON_DAYS = 3

# KBO 선발투수 xFIP 보정 — findings/박빙과xFIP.md 에서 검증된 신호를 λ에 반영한다.
# 상대 선발의 xFIP(9이닝 기준)가 리그 중앙값보다 나쁠수록 그 팀이 낼 점수의 λ를
# 올린다. 선발이 경기의 약 60%만 던지고 회귀가 있어 계수는 1 미만이다.
#
# pitcher_backtest.py (2023-04~2026-07 KBO 승패 2,557경기): 어떤 k 도 검증 Brier 를
# 단조 개선했고 ROI 는 악화되지 않았다(채택 기준 통과). 판정은 findings/선발_람다반영.md.
# 문헌·물리(≈60% 이닝 점유 × ≈0.6 회귀)에 맞춰 그리드 최댓값(0.75) 대신 보수적으로
# 0.35 가 검증됐다.
# ⚠️ 2026-09-04: 0.35 배포 후 generate_v2 가 LedgerConflictError 로 실패했다.
#    이미 원장에 기록된 사전 결정과 같은 decision_id 로 xFIP 보정된 확률을 다시
#    쓰려다 충돌한다. 원장 재기록 경로가 보정을 받아들이게 만들기 전까지 0 으로 둔다
#    (배선·조회기·백테스트는 그대로. 상수만 되돌린 것). findings/선발_람다반영.md.
STARTER_XFIP_LAMBDA_K = 0.0


def team_tiers() -> dict:
    """(연도, 팀) → 등급. 없으면 0(모름)."""
    from matches import load_matches
    from collections import Counter
    m = load_matches()
    m = m[m["sport"] == "sc"]
    cnt: Counter = Counter()
    for r in m.itertuples():
        cnt[(r.year, r.home_team, r.league)] += 1
        cnt[(r.year, r.away_team, r.league)] += 1
    best: dict = {}
    for (y, t, lg), n in cnt.items():
        k = (int(y), str(t))
        if k not in best or n > best[k][1]:
            best[k] = (lg, n)
    return {k: TIER.get(v[0], 0) for k, v in best.items()}


def lineup_profiles() -> dict:
    """K리그 팀별 로테이션 성향 — 해설에 쓸 '이 팀은 어떤 팀인가'.

    ⚠️ 우위로는 못 쓴다. 리그 안에서 교체 인원과 결과는 무관했다
       (승률 0–1명 35.2% · 2–3명 37.1% · 4–5명 34.5% · 6명+ 35.9%, 단조성 없음).
       그래도 **경기 내용**으로는 쓸 수 있다 — 어떤 팀은 선발을 계속 갈고
       어떤 팀은 한 XI 로 간다. 라인업이 킥오프 1시간 전에 나온다는 건
       '이번 경기 예측에 늦다' 는 뜻이지 '과거를 못 본다' 는 뜻이 아니다.
    """
    f = ROOT / "data" / "processed" / "lineup_soccer.csv"
    try:
        d = read_frame("processed_lineup_soccer", f)
    except Exception:
        return {}
    if d.empty:
        return {}
    d = d.dropna(subset=["churn"])
    out = {}

    def keys(name: str) -> set:
        """프로토와 네이버가 팀 이름을 다르게 쓴다(김천상무↔김천, 광주FC↔광주).
        접미사를 떼어 둘 다 등록한다."""
        n = str(name)
        ks = {n}
        for suf in ("FC", "상무", "유나", "아이", "시티", "삼성", "현대", "SK"):
            if n.endswith(suf) and len(n) > len(suf):
                ks.add(n[: -len(suf)])
        return ks

    for team, g in d.groupby("team"):
        if len(g) < 20:            # 표본이 적으면 성향이라 부를 수 없다
            continue
        rec = {
            "churn": round(float(g["churn"].mean()), 1),
            "reserve": round(float(g["n_reserve"].mean()), 1),
            "form_change": round(float(g["formation_changed"].mean()), 2),
            "formation": g["formation"].value_counts().index[0],
            "n": int(len(g)),
        }
        for k in keys(team):
            out.setdefault(k, rec)
    return out


def starters(refresh: bool = False) -> dict:
    """날짜·팀 별칭으로 정규화한 경기별 선수 정보 인덱스.

    ⚠️ 왜 붙이나: 선발은 **경기마다 바뀌고 시장이 늦게 반영할 수 있는** 몇 안 되는
       정보다(피처 심사 3조건 통과). 실측으로는 시장을 못 이겼지만
       (Brier +0.006), **사람이 경기를 이해하는 데는 필요한 정보다.**
       숫자가 시장을 못 이긴다는 것과 화면에 안 보여줘도 된다는 건 다른 얘기다.

    팀 조합만 키로 쓰면 MLB 3연전의 어제 선발을 오늘 경기에 붙일 수 있다. 날짜를
    반드시 포함하고, team_map 의 검증된 프로토↔자료원 별칭을 통과시킨다.
    """
    if refresh:
        try:
            # 30분 전용 looper가 아직 배포되지 않았어도 기존 시간별 생성기가 보조한다.
            # 외부 장애면 collect 자체가 직전 MLB 캐시를 유지한다.
            records = collect_player_info()
            localized = localize_player_names(records)
            print(f"선수명 한글화 {localized['localized']}/{localized['players']}명 "
                  f"(새 요청 {localized['calls']}회 · 미처리 {localized['pending']}명)")
            return game_index(records)
        except Exception as exc:  # noqa: BLE001 — 화면은 직전 캐시로 계속 만들어야 한다
            print(f"선수정보 시간별 갱신 실패 — 직전 캐시 사용: {type(exc).__name__}: {exc}")
    return game_index()


def team_lambdas() -> dict:
    """리그·팀별 + **팀별(리그 무관)** 최근 득실 → λ 재료.

    ⚠️ 왜 팀별 풀링까지 만드나 — 컵대회 때문이다.
       λ 키를 (리그, 팀)으로만 두면 컵대회는 경기 수가 적어 8경기 문턱을 영영 못 넘는다.
       FC서울은 K리그1 에 20경기가 있는데도 (한국FA컵, FC서울)로는 4경기뿐이다.
       그 결과 한국FA컵 64건이 **전부** 버려지고 있었다.

       팀 단위로 풀링하면 예측 가능한 컵 경기가 **64건 → 1,032건(16배)** 이 된다.

    ⚠️ 단, 컵은 모델이 더 못 맞힌다 — 로테이션과 이종등급 대결 때문이다.
       실측(승무패 Brier, 모델−시장): 리그 +0.028 vs **컵 +0.043**, 4년 내내 일관.
       그래서 값은 내되 `lam_src="풀링"` 으로 표시하고 신뢰도를 낮게 본다.
       (컵 압축 자체를 보정하려 했으나 기울기 차이 −0.173 의 95%CI 가
        [−0.389, +0.055] 로 0 을 포함하고 2026 년엔 부호가 반대라 넣지 않았다.)
    """
    from matches import load_matches
    m = load_matches().sort_values("kickoff")
    gf: dict = defaultdict(lambda: deque(maxlen=W_LONG))
    ga: dict = defaultdict(lambda: deque(maxlen=W_LONG))
    gfT: dict = defaultdict(lambda: deque(maxlen=W_LONG))   # 팀 단위(리그 무관)
    gaT: dict = defaultdict(lambda: deque(maxlen=W_LONG))
    for r in m.itertuples():
        competition_season = season_key(str(r.league), pd.Timestamp(r.kickoff))
        gf[(r.league, r.home_team)].append((competition_season, r.home_score))
        ga[(r.league, r.home_team)].append((competition_season, r.away_score))
        gf[(r.league, r.away_team)].append((competition_season, r.away_score))
        ga[(r.league, r.away_team)].append((competition_season, r.home_score))
        gfT[r.home_team].append((competition_season, r.home_score))
        gaT[r.home_team].append((competition_season, r.away_score))
        gfT[r.away_team].append((competition_season, r.away_score))
        gaT[r.away_team].append((competition_season, r.home_score))
    return {"gf": gf, "ga": ga, "gfT": gfT, "gaT": gaT}


W_LONG = 40                 # 평균에 쓰는 최대 경기 수
# 2배 시즌가중은 축구에서만 시간순 검증됐다. 다른 종목으로 근거를 외삽하지 않는다.
SEASON_BOOST_BY_SPORT = {"sc": 2.0}


def _wmean(rec, target_season: int, sport: str) -> float:
    """종목별 검증 범위 안에서만 실제 대회 시즌을 가중한 평균.

    ⚠️ 왜 균등이 아닌가 — 실측으로 정했다. 축구 승무패 8,026건(2025~) 검증:
         균등20(구)      Brier 0.62113
         지수감쇠 10      0.61973
         **시즌가중 2배   0.61947**  ← 채택
         지수+시즌 2배    0.62069   (섞으면 오히려 나빠진다)
       그리고 **네 해 모두** 균등20보다 나았다(+3.1 / +1.3 / +1.6 / +1.8, ×1000).
       시장과의 격차를 약 5% 좁힌다 — 여전히 못 이기지만 방향은 확실하다.

       이 근거는 축구에만 있으므로 야구·농구·배구는 같은 40경기 창의 균등평균이다.
    """
    r = list(rec)[-W_LONG:]
    season_boost = SEASON_BOOST_BY_SPORT.get(sport, 1.0)
    w = np.array([
        season_boost if competition_season == target_season else 1.0
        for competition_season, _ in r
    ])
    v = np.array([x for _, x in r], dtype=float)
    return float((v * w).sum() / w.sum())


HOME_MULT = {"bs": 1.03, "sc": 1.12, "bk": 1.02, "vl": 1.05}


def lambdas_for(
    st: dict,
    league: str,
    home: str,
    away: str,
    sport: str,
    *,
    game_datetime: pd.Timestamp,
):
    """(λ홈, λ원정, 출처). 리그 키가 얇으면 **팀 단위 풀링**으로 떨어진다."""
    kh, ka = (league, home), (league, away)
    if len(st["gf"][kh]) >= 8 and len(st["gf"][ka]) >= 8:
        H = (st["gf"][kh], st["ga"][kh]); A = (st["gf"][ka], st["ga"][ka]); src = "리그"
    elif len(st["gfT"][home]) >= 8 and len(st["gfT"][away]) >= 8:
        # 컵대회 등 — 그 팀이 다른 리그에서 쌓은 기록을 끌어온다
        H = (st["gfT"][home], st["gaT"][home]); A = (st["gfT"][away], st["gaT"][away])
        src = "풀링"
    else:
        return None
    target_season = season_key(league, pd.Timestamp(game_datetime))
    hm = HOME_MULT.get(sport, 1.05)
    lh = (_wmean(H[0], target_season, sport)
          + _wmean(A[1], target_season, sport)) / 2 * hm
    la = (_wmean(A[0], target_season, sport)
          + _wmean(H[1], target_season, sport)) / 2
    return float(lh), float(la), src


# 선택지 이름은 bets.SEL_NAMES 가 정본이다 (사본을 만들지 말 것).

def _market_result_space(M, sport: str):
    """Return the settlement result space shared by every market formula.

    Baseball, basketball and volleyball primary markets do not settle on a
    drawn final score.  Removing that mass only inside the win market makes
    totals, parity and margin bands contradict the displayed win probability.
    Apply the sport contract once before dispatching to any market formula.
    """

    contract = get_sport_contract(sport)
    result = np.asarray(M, dtype=float)
    if not contract.condition_on_non_draw:
        return result
    result = result.copy()
    np.fill_diagonal(result, 0.0)
    total = float(result.sum())
    return result / total if total > 0.0 else None


def market_probs(M, sport: str, fam: str, nw: int, line: float | None):
    # 프로토 배구 언더오버·홀짝은 총 *포인트* 시장이다. 현재 배구 모델의 단위는
    # 세트이므로 3~5 세트 분포로 120~190 포인트 라인을 가격 매기지 않는다.
    if sport == "vl" and fam in ("언더오버", "홀짝"):
        return None
    M = _market_result_space(M, sport)
    if M is None:
        return None
    if fam == "승패" and nw == 2:
        h, _, a = p_win(M)
        s = h + a
        return [h / s, a / s] if s > 0 else None
    if fam == "승무패" and nw == 3:
        return list(p_win(M))
    if fam == "언더오버" and nw == 2 and line is not None:
        po = p_over(M, line)
        return [1 - po, po]
    if fam == "핸디캡" and line is not None:
        w, d, l = p_handicap(M, line)
        if nw == 2:
            s = w + l
            return [w / s, l / s] if s > 0 else None
        return [w, d, l]
    if fam == "승①패" and nw == 3:
        return list(p_one_run(M))
    if fam == "승⑤패" and nw == 3:
        return list(p_margin_band(M, 5))
    if fam == "홀짝" and nw == 2:
        po = p_odd(M)
        return [po, 1 - po]              # [홀, 짝]
    return None


def _selftest() -> int:
    """실제 데이터에 나오는 모든 (마켓, 선택지수) 조합을 사이트가 그릴 수 있나.

    이게 없으면 새 마켓이 생겼을 때 **사이트에 'sel0/sel1' 이 그대로 나간다.**
    실제로 승⑤패·홀짝이 그랬다 — 분석 코드만 고치고 생성기를 안 고쳤다.
    """
    import numpy as _np
    df = read_frame("processed_games", ROOT / "data/processed/games.csv")
    # 취소 경기는 배당이 1.00/1.00 이고 사이트에 올라가지 않는다.
    # (승①패인데 n_way=2 인 29건이 전부 이것이었다 — 진짜 구멍이 아니다)
    if "is_void" in df.columns:
        df = df[~df["is_void"].astype(str).str.lower().isin(("true", "1"))]
    df = df[df["result"].astype(str) != "취소"]
    combos = (df.groupby(["sport", "market_family", "n_way"]).size()
                .sort_values(ascending=False))
    sample_lambdas = {
        "bs": (4.5, 4.2), "sc": (1.4, 1.1),
        "bk": (108.0, 105.0), "vl": (2.8, 2.5),
    }
    fails = []
    # 배당이 없는 행(n_way=0)과 미분류는 애초에 사이트에 안 올라간다
    SKIP = {"미분류"}
    # 전반 마켓은 **일부러** 모델 확률이 없다. 풀게임 분포로 값을 매기면 가짜 우위가 나온다.
    UNPRICED_OK = "전반"
    print("사이트 렌더 가능성 검사")
    for (sport, fam, nw), n in combos.items():
        nw = int(nw)
        if nw == 0 or fam in SKIP:
            print(f"  ⏭ {fam:<6} {nw}-way {n:>7,}건 (사이트 대상 아님)")
            continue
        if fam.startswith(UNPRICED_OK):
            names = SEL_NAMES.get((fam, nw))
            ok = names is not None and len(names) == nw
            print(f"  {'⏭' if ok else '🔴'} {fam:<8} {nw}-way {n:>7,}건 "
                  f"(전반 — 모델 가격 없음이 정상"
                  + ("" if ok else ", **이름이 없어 sel0 노출**") + ")")
            if not ok:
                fails.append((fam, nw, n, ["전반인데 이름없음"]))
            continue
        names = SEL_NAMES.get((fam, nw))
        line = (180.5 if sport == "vl" and fam == "언더오버" else
                1.5 if fam in ("언더오버", "핸디캡") else None)
        lambdas = sample_lambdas.get(str(sport), (4.5, 4.2))
        M = probability_matrix_from_lambdas(str(sport), *lambdas)
        pm = market_probs(M, str(sport), fam, nw, line)
        bad = []
        if names is None:
            bad.append("이름없음→sel0/sel1 노출")
        elif len(names) != nw:
            bad.append(f"이름 {len(names)}개 ≠ {nw}")
        unit_mismatch = sport == "vl" and fam in ("언더오버", "홀짝")
        if pm is None:
            if not unit_mismatch:
                bad.append("모델확률 없음→비교 불가")
        elif len(pm) != nw or abs(sum(pm) - 1) > 1e-6:
            bad.append(f"확률 len={len(pm)} 합={sum(pm):.4f}")
        mark = "✅" if not bad else "🔴"
        print(f"  {mark} {fam:<6} {nw}-way {n:>7,}건"
              + (f"  ← {', '.join(bad)}" if bad else f"  {'/'.join(names)}"))
        if bad:
            fails.append((fam, nw, n, bad))
    # ---- 팀명 정규화 — 유령 경기 회귀 검사
    # 🔴 `clean()` 이 소수점을 못 벗겨서 핸디캡 마켓이 별개 경기로 갈렸고,
    #    사이트 484경기 중 162건(33%)이 유령이었다. 다시 나면 여기서 잡는다.
    print("\n팀명 정규화 검사")
    for raw, want in (("야쿠르트 5", "야쿠르트"), ("3 히로카프", "히로카프"),
                      ("세이부 5.5", "세이부"), ("한신 -0.5", "한신"),
                      ("-0.5 한신", "한신"), ("2.5 두산", "두산"), ("LG", "LG")):
        got = clean(raw)
        if got != want:
            fails.append(("clean", 0, 0, [f"{raw!r}→{got!r} (기대 {want!r})"]))
            print(f"  🔴 clean({raw!r}) = {got!r} ≠ {want!r}")
    # ⚠️ "끝에 숫자가 있으면 실패" 로 짜면 **샬케04·마인츠05** 가 걸린다 —
    #    팀명 자체에 숫자가 붙는다. 잡아야 하는 건 **띄어쓰기로 분리된 숫자 토큰**이다.
    _NUMTOK = re.compile(r"(^\s*-?\d+(?:\.\d+)?\s+)|(\s+-?\d+(?:\.\d+)?\s*$)")
    left = [x for c in ("home", "away") for x in df[c].astype(str).map(clean)
            if _NUMTOK.search(x)]
    if left:
        fails.append(("clean", 0, len(left), ["벗긴 뒤에도 숫자 토큰이 남았다"]))
        print(f"  🔴 정규화 후에도 숫자 토큰이 남은 행 {len(left):,}건 — 예: {left[:3]}")
    else:
        print(f"  ✅ 정수·소수·앞뒤 모두 벗긴다 (유령 경기 없음, {len(df)*2:,}행 검사)")
        print("     ※ 샬케04·마인츠05 처럼 팀명에 붙은 숫자는 남기는 게 맞다")

    # ---- 모지바케 — 수집 시 charset 추측이 빗나가면 여기서 잡힌다
    # 🔴 11개 회차 3,429행이 통째로 깨진 채 저장돼 있었다. `result` 까지 깨져서
    #    ('нҷҲмҠ№'=홈승) 그 행들이 모든 분석에서 조용히 빠졌다.
    _MOJI = re.compile(r"[Ѐ-ӿĀ-ſ]")
    dirty = {c: sum(1 for v in df[c].tolist() if isinstance(v, str) and _MOJI.search(v))
             for c in ("home", "away", "result", "league")}
    tot = sum(dirty.values())
    if tot:
        fails.append(("모지바케", 0, tot, [f"{k}={v}" for k, v in dirty.items() if v]))
        print(f"  🔴 모지바케 {tot:,}건 — {dirty}")
        print("     → wisetoto.repair_mojibake 가 못 되돌린 계열이 있다")
    else:
        print("  ✅ 모지바케 없음 (팀명·결과·리그에 키릴/라틴확장 0건)")

    if fails:
        tot = sum(f[2] for f in fails)
        print(f"\n🔴 {len(fails)}개 항목 {tot:,}건이 사이트에서 깨진다")
        return 1
    print("\n✅ 모든 마켓이 이름·확률 둘 다 있고, 팀명도 깨끗하다")
    return 0


def _form_dict(f) -> dict | None:
    if f is None:
        return None
    return {"w": f.w, "l": f.l, "d": f.d, "last10": f.last10_str,
            "streak": f"{f.streak_n}{f.streak_kind}" if f.streak_n >= 2 else "",
            "home": f"{f.home_w}-{f.home_l}", "away": f"{f.away_w}-{f.away_l}",
            "avg_scored": round(f.avg_scored, 1) if f.avg_scored else None,
            "avg_conceded": round(f.avg_conceded, 1) if f.avg_conceded else None,
            "rest_days": f.rest_days, "trend": f.trend}


def _as_float(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _market_context(options: list[dict]) -> dict:
    """해설이 실제 발매선과 교차 마켓의 충돌을 읽도록 필요한 값만 뽑는다.

    이 문맥은 새로운 예측 점수가 아니다. 승패 시장의 확신이 득점 모델·핸디캡·
    마진 밴드와 동시에 어긋나는지 설명하기 위한 진단값이다.
    """
    context: dict = {}

    totals = [o for o in options if o.get("market") == "언더오버"]
    if totals:
        first = totals[0]
        line = _as_float(first.get("line"))
        if line is None:
            m = _LINE.search(str(first.get("label") or ""))
            line = _as_float(m.group(1)) if m else None
        if line is not None:
            context["total"] = {
                "line": line,
                "label": first.get("label") or f"U/O {line:g}",
            }

    handicap = [o for o in options if o.get("market") == "핸디캡"]
    if handicap:
        home = next((o for o in handicap if o.get("선택") == "핸디홈"), None)
        away = next((o for o in handicap if o.get("선택") == "핸디원정"), None)
        if home and away:
            context["handicap"] = {
                "label": home.get("label") or away.get("label") or "실제 라인",
                "home_market": _as_float(home.get("시장확률")),
                "home_model": _as_float(home.get("모델확률")),
                "away_market": _as_float(away.get("시장확률")),
                "away_model": _as_float(away.get("모델확률")),
            }

    close = next((o for o in options
                  if o.get("market") in ("승①패", "승⑤패")
                  and o.get("선택") in ("1점차", "5점차")), None)
    if close:
        context["margin_band"] = {
            "label": close.get("선택"),
            "close_market": _as_float(close.get("시장확률")),
            "close_model": _as_float(close.get("모델확률")),
        }

    return context


_PRE = ("FC",)
_SUF = ("FC", "HD", "SK", "하나", "상무", "유나", "아이", "시티", "삼성", "현대", "스틸")


def _norm_team(n: str) -> str:
    """프로토와 네이버 표기 차이 — FC서울↔서울, 울산HD↔울산."""
    n = str(n).strip()
    for p in _PRE:
        if n.startswith(p) and len(n) > len(p):
            n = n[len(p):]
            break
    for s in _SUF:
        if n.endswith(s) and len(n) > len(s):
            n = n[: -len(s)]
            break
    return n


def _load_starter_form() -> "StarterForm | None":
    """선발 xFIP 조회기. 매 산출물 주기 최신 박스스코어에서 새로 만든다(약 0.5초).

    수집기가 갱신한 박스스코어를 먼저 사용하고, 읽을 수 없을 때 저장된 xFIP를
    사용한다. 운영에서는 두 입력 모두 DB에서만 읽는다.
    """
    try:
        return StarterForm.from_boxscores(load_starter_boxscores())
    except (OSError, ValueError):
        pass
    try:
        return StarterForm.from_artifact(STARTER_XFIP_ARTIFACT)
    except (OSError, ValueError, KeyError):
        return None


def _round_years(live_odds: dict, published: dict) -> dict[int, int]:
    """회차가 속한 연도. 새해에는 1회차와 전년도 마지막 회차가 함께 남아 있다."""
    years = {int(game["round"]): int(game["year"])
             for section in ("past", "live") for game in published.get(section) or []
             if game.get("round") and game.get("year")}
    years.update((int(rnd), int(year)) for rnd, year in (live_odds.get("seasons") or {}).items())
    return years


def _archive_rounds(season: int) -> list[int]:
    """Find round hints in the active store without requiring archive exports."""
    if database_enabled():
        prefix = f"archive:{season}:"
        return sorted({int(name[len(prefix):])
                       for name in RuntimeDatabase().document_names(prefix)
                       if name.startswith(prefix) and name[len(prefix):].isdigit()})
    return sorted(int(p.name.removesuffix(".html.gz"))
                  for p in (CACHE / str(season)).glob("*.html.gz")
                  if p.name.removesuffix(".html.gz").isdigit())


def _fixture_lambdas(
    st: dict,
    *,
    year: int,
    round_no: int,
    date_text: str,
    league: str,
    home: str,
    away: str,
    sport: str,
    tiers: dict,
    starters: dict | None = None,
    starter_form: "StarterForm | None" = None,
):
    """배당 유무와 무관하게 한 경기의 최종 λ를 한 경로에서 계산한다."""
    kickoff = _game_datetime({"year": year, "round": round_no, "date": date_text})
    if kickoff is None:
        return None
    lam = lambdas_for(
        st,
        league,
        home,
        away,
        sport,
        game_datetime=kickoff,
    )
    if not lam:
        return lam

    # KBO — 예고된 양 선발이 확보되면 검증된 xFIP 보정을 적용한다.
    if (STARTER_XFIP_LAMBDA_K and sport == "bs" and league == "KBO"
            and starter_form is not None and starters):
        matched = match_game(starters, league, date_text, home, away) or {}
        home_sp, away_sp = matched.get("home"), matched.get("away")
        if home_sp and away_sp:
            delta = starter_form.matchup_delta(
                home_sp, away_sp, kickoff.date().isoformat())
            if delta is not None:
                adjusted = apply_xfip_lambda_adjust(
                    lam, delta, STARTER_XFIP_LAMBDA_K)
                if adjusted is not None:
                    return adjusted
        return lam

    if sport != "sc":
        return lam

    # 풀링 λ는 상대 리그 강도를 직접 구분하지 못한다. 기존에 검증된 국내 축구
    # 이종등급 보정을 배당 공개 여부와 무관하게 동일하게 적용한다.
    fixture_year = int(kickoff.year)
    th = tiers.get((fixture_year, _norm_team(home)), 0) \
        or tiers.get((fixture_year, home), 0)
    ta = tiers.get((fixture_year, _norm_team(away)), 0) \
        or tiers.get((fixture_year, away), 0)
    if not (th and ta and th != ta):
        return lam
    up_home = th < ta
    delta = TIER_EDGE / 2
    lh = max(0.15, lam[0] + (delta if up_home else -delta))
    la = max(0.15, lam[1] + (-delta if up_home else delta))
    return float(lh), float(la), lam[2] + "+등급보정"


def _carry_single_eligible(game: dict, row) -> bool:
    """한경기구매 지정을 경기 dict 에 싣고 그 행(게임번호)의 값을 돌려준다.

    지정은 게임번호(마켓 행) 단위라 선택지마다 따로 싣는다. 경기 단위 값은
    '지정된 마켓이 하나라도 있는가' 다. 필드가 없는 옛 행은 False 로 본다.
    """
    row_single = getattr(row, "single_eligible", False) is True
    game["single_eligible"] = bool(game.get("single_eligible")) or row_single
    return row_single


def _lambda_fields(lam) -> dict:
    """마켓·홈승률·스코어 전망이 공유할 원본 정밀도의 λ 필드."""
    return {
        "lam_home": lam[0] if lam else None,
        "lam_away": lam[1] if lam else None,
        "lam_src": lam[2] if lam else None,
    }


_STORY_FAIL: list = []
_CONTEXT_STORE: ContextStore | None = None
_DATE_TIME = re.compile(r"(\d{2})\.(\d{2}).*?(\d{2}):(\d{2})")


def _published_future_exists(year: int) -> bool:
    """발매 조회가 0건이어도 기존 산출물에 아직 시작 전 경기가 있는가."""
    path = OUT / "picks_v2.json"
    try:
        doc = load_artifact("picks_v2", path) or {}
    except ValueError:
        return False
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    for game in doc.get("live", []):
        match = _DATE_TIME.search(str(game.get("date") or ""))
        if not match:
            continue
        month, day, hour, minute = map(int, match.groups())
        try:
            if datetime(year, month, day, hour, minute, tzinfo=now.tzinfo) > now:
                return True
        except ValueError:
            continue
    return False


def _enrich_published_only(store: ContextStore, runtime: PredictionRuntime) -> int:
    """원천 무응답 때 목록을 보존하되 시작 전 예측은 반드시 원장에 남긴다."""
    path = OUT / "picks_v2.json"
    doc = load_artifact("picks_v2", path)
    if doc is None:
        raise RuntimeError("picks_v2 artifact is missing from the runtime database")
    result, matched = enrich_existing(doc, store)
    observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cutoff = datetime.fromisoformat(observed_at)
    recordable = []
    for game in [*(result.get("live") or []), *(result.get("past") or [])]:
        kickoff = _game_datetime(game)
        if game.get("status") in ("정산", "결과확인"):
            recordable.append(game)  # 이미 저장된 예측의 공식 결과도 계속 정산한다.
        elif (game.get("status") in ("경기전", "배당대기")
              and kickoff is not None
              and datetime.fromisoformat(kickoff_utc(kickoff)) - timedelta(minutes=30) > cutoff):
            recordable.append(game)
    ledger_sync = _sync_prediction_runtime(runtime, recordable, observed_at=observed_at)
    records = runtime.ui_records()
    for game in [*(result.get("live") or []), *(result.get("past") or [])]:
        _attach_prediction_record(game, records)
    result.setdefault("prediction_pipeline", {})["sync"] = ledger_sync
    persist_artifact("picks_v2", result, path)
    commentary_llm.flush()
    print(f"⚠️ 발매 중 회차 응답 0건 — 기존 예정 경기를 보존하고 컨텍스트 {matched}경기만 갱신")
    return 0


def _unpublished_market_commentary(home: str, away: str) -> str:
    return (
        f"{home}와 {away}의 배당이 아직 발표되지 않아 시장 방향과 확률은 "
        "정하지 않는다."
    )


def _attach_story(g: dict, forms: dict, h2h: dict, st: dict,
                  by_team: dict | None = None, h2h_any: dict | None = None,
                  lineups: dict | None = None, shots: dict | None = None,
                  narrative: bool = True) -> None:
    """경기 하나에 최근폼·상대전적·선발·줄글 해설을 붙인다.

    수치만 있으면 '해석' 이지 '분석' 이 아니다. 모델이 시장을 못 이긴다는 것과
    경기 정보를 안 보여줘도 된다는 건 별개다.
    """
    lg, ht, at = g["league"], g["home"], g["away"]
    by_team = by_team or {}
    kickoff = _game_datetime(g)
    fh = form_for_game(forms.get((lg, ht)) or by_team.get(ht), kickoff)
    fa = form_for_game(forms.get((lg, at)) or by_team.get(at), kickoff)
    g["form_src"] = "리그" if forms.get((lg, ht)) else ("풀링" if fh else None)
    g["form_home"], g["form_away"] = _form_dict(fh), _form_dict(fa)
    g["h2h"] = h2h_text(h2h, lg, ht, at)
    if not g["h2h"] and h2h_any:
        alt = h2h_any.get((ht, at)) or h2h_any.get((at, ht))
        if alt:
            g["h2h"] = h2h_text(h2h, alt[0], ht, at)
    g["선발"] = match_game(st, lg, g.get("date", ""), ht, at)
    # 라인업 성향 — 예측이 아니라 팀 성질이다
    lp = lineups or {}
    def _lp(name: str):
        n = str(name)
        if n in lp:
            return lp[n]
        for suf in ("FC", "상무", "유나", "아이", "시티", "삼성", "현대", "SK"):
            if n.endswith(suf) and n[: -len(suf)] in lp:
                return lp[n[: -len(suf)]]
        return None

    g["라인업"] = {k: v for k, v in (("home", _lp(ht)), ("away", _lp(at))) if v}
    sh = shots or {}
    g["슈팅폼"] = {k: v for k, v in
                 (("home", sh.get(ht) or sh.get(_norm_team(ht))),
                  ("away", sh.get(at) or sh.get(_norm_team(at)))) if v}

    # make_preview 의 p_market 은 언제나 '홈' 확률이다. 옵션 정렬이 바뀌어 원정이
    # 먼저 와도 방향이 뒤집히지 않게 홈 행을 명시적으로 고른다.
    base_home = next((o for o in g["options"]
                      if o["market"] in ("승패", "승무패") and o["선택"] == "홈"), None)
    o_h = o_a = None
    for o in g["options"]:
        if o["market"] in ("승패", "승무패"):
            if o["선택"] == "홈":
                o_h = o["배당"]
            elif o["선택"] == "원정":
                o_a = o["배당"]
    p_mkt = base_home["시장확률"] if base_home else None
    extra = []
    for side, name in (("home", ht), ("away", at)):
        v = g["라인업"].get(side)
        if not v:
            continue
        # ⚠️ '몇 명 바꿨나' 가 아니라 '주전이 아닌 선수를 몇 명 냈나' 로 쓴다.
        #    실측상 교체 인원 수는 결과와 무관했고(승률 34.5~37.1%),
        #    **비주전 투입**만 단조로 갈렸다(0–1명 45.7% → 6명+ 30.1%).
        if v["reserve"] >= 4.5:
            extra.append(f"{josa(name, '은', '는')} 주전이 아닌 선수를 평균 {v['reserve']}명 선발로 내는 팀이다")
        elif v["reserve"] <= 3.2:
            extra.append(f"{josa(name, '은', '는')} 주전 XI 를 거의 그대로 쓴다(비주전 평균 {v['reserve']}명)")
        if v["form_change"] <= 0.10:
            extra.append(f"{josa(name, '은', '는')} {v['formation']} 를 사실상 고정으로 쓴다")
        elif v["form_change"] >= 0.40:
            extra.append(f"{josa(name, '은', '는')} 포메이션을 경기마다 바꾼다(변경률 "
                         f"{v['form_change']*100:.0f}%)")
    for side, name in (("home", ht), ("away", at)):
        v = g["슈팅폼"].get(side)
        if not v:
            continue
        diff = v["sog"] - v["sog_a"]
        if abs(diff) >= 1.5:
            extra.append(f"{josa(name, '은', '는')} 최근 10경기 유효슈팅 {v['sog']}대 {v['sog_a']}로 "
                         f"내용에서 {'앞선다' if diff > 0 else '밀린다'}")
        if v["conv"] is not None and v["conv"] <= 0.22:
            extra.append(f"{josa(name, '은', '는')} 유효슈팅 대비 득점이 {v['conv']:.2f}로 낮아 "
                         f"만들고도 못 넣는 경기가 있다")
    g["라인업메모"] = ". ".join(extra) + ("." if extra else "")
    market_context = _market_context(g["options"])
    g["시장문맥"] = market_context
    # 경기 내부·외부·공개 픽 흐름은 경기와 관측 시점이 맞는 자료만 붙인다.
    # 아직 검증 전이므로 최종 확률은 바꾸지 않고 설명 근거로만 사용한다.
    evidence = _CONTEXT_STORE.evidence_for(g) if _CONTEXT_STORE else None
    g["경기근거"] = evidence
    dynamic_text = context_narrative(evidence)
    protected = evidence.get("protected_entities", []) if evidence else []
    if not narrative:
        # 배당 발표 경기는 웹의 구조화 reason 한 경로만 사용한다. 별도 긴 해설을
        # 만들어 전송한 뒤 화면에서 버리거나, 다른 마켓 결론과 충돌시키지 않는다.
        g["해설"] = None
        g["해설기본"] = None
        g["설명메타"] = { "kind": "structured_ui", "affects_probability": False }
        g["근거해설"] = (commentary_llm.polish(dynamic_text, protected_terms=protected)
                         if dynamic_text else None)
        g["근거해설방식"] = commentary_llm.last_status() if dynamic_text else None
        return

    try:
        if p_mkt is None:
            # 배당 미발표를 50:50 시장으로 바꾸면 존재하지 않는 가격과 방향을 만든다.
            # 상세 선수·팀 자료는 별도 탭에서 보여 주고 요약은 미발표 사실만 말한다.
            base_commentary = _unpublished_market_commentary(ht, at)
        else:
            base_commentary = make_preview(
                ht, at, lg, fh, fa, h2h,
                # 운영 확률은 시장 기준이다. 검증 전 홈승률을 최종 예상처럼
                # 문장에 다시 섞지 않는다.
                p_mkt, p_mkt, o_h or 0, o_a or 0,
                g.get("payout") or 88.0, 0.0, 0.0,
                sport=g["sport"], market_context=market_context,
            )
        if g.get("라인업메모"):
            base_commentary = (base_commentary or "") + " " + g["라인업메모"]
        # 템플릿 문장을 LLM 이 말투만 다듬는다. 사실은 건드리지 않는다.
        # 키가 없거나·실패하거나·검사에 걸리면 템플릿 원문이 그대로 남는다.
        template_commentary = base_commentary
        # 시장 자료가 없을 때는 생성형 AI도 호출하지 않는다. 미발표 상태를 그럴듯한
        # 50:50 확률로 채우는 경로 자체를 없앤다.
        base_commentary = (template_commentary if p_mkt is None
                           else commentary_llm.polish(
                               template_commentary, protected_terms=[ht, at]))
        g["해설방식"] = ("template_market_unpublished" if p_mkt is None
                         else commentary_llm.last_status())
        g["설명메타"] = {
            "kind": ("llm_assisted" if base_commentary != template_commentary
                     else "deterministic"),
            "affects_probability": False,
        }
        g["해설기본"] = base_commentary
        g["해설"] = with_player_context(
            base_commentary, ht, at, g["sport"], g.get("선발"))
        g["근거해설"] = (commentary_llm.polish(dynamic_text, protected_terms=protected)
                         if dynamic_text else None)
        g["근거해설방식"] = commentary_llm.last_status() if dynamic_text else None
    except Exception as e:
        # ⚠️ 조용히 삼키면 안 된다. 실제로 make_preview 가 NameError 를 던지는데
        #    해설 0건이 그대로 배포됐다. 화면엔 그냥 '해설 없음' 으로 보인다.
        g["해설"] = None
        _STORY_FAIL.append(f"{g['league']} {g['home']}vs{g['away']}: {type(e).__name__} {e}")


# ⚠️ 퇴화 확률 = 모델이 그 마켓을 못 매긴 것이다.
#    실측 2026-07-29: 배구 언더오버 라인이 140.5~185.5(총 **득점**)인데
#    score_dist 는 배구를 **세트**로 모델링한다. 그래서 p_over 가 그대로 0 이 되고
#    "언더 100% · 예상손익 +76%" 라는 가짜 우위가 화면에 찍혔다.
#    (연구 수치에도 샜다 — 배구 언더오버 모델 Brier 0.489 vs 시장 0.250)
#    유한 배당이 걸린 선택지에 확률 0/1 은 존재할 수 없다. 값을 버린다.
_EPS = 1e-6


def _sane(pm):
    if pm is None:
        return None
    if any((p <= _EPS or p >= 1 - _EPS) for p in pm):
        return None
    return pm


def _remove_hindsight_prediction(game: dict) -> None:
    """사전 원장이 없는 종료 경기에서 현재시점 모델 산출물을 제거한다."""
    has_record = bool(game.get("prediction_record"))
    game["추천"] = None
    game["홈승률"] = None
    game["prediction_status"] = (
        "recorded_pregame" if has_record else "prediction_ledger_required"
    )
    game["해설"] = None
    game["해설기본"] = None
    game.pop("설명메타", None)
    game.pop("decision_snapshot", None)
    game.pop("probability_pipeline", None)
    recorded_forecast = (game.get("prediction_record") or {}).get("score_forecast")
    recorded_markets = game.get('market_prediction_record') or {}
    if recorded_markets.get('market_recommendations'):
        game['market_recommendations'] = recorded_markets['market_recommendations']
    else:
        game.pop('market_recommendations', None)
    if recorded_forecast:
        game["score_forecast"] = recorded_forecast
    else:
        game.pop("score_forecast", None)
    for option in game.get("options", []):
        option["모델확률"] = None
        option["예상손익"] = None
        option["괴리"] = None
        option["AI잔차"] = None
        option["AI반영"] = False
        option["최종확률"] = option.get("시장확률")
        option["확률근거"] = "shin_market"
        option.pop("추천점수", None)
        option.pop("제외", None)


def _recorded_predictions(path: Path | None = None) -> dict[str, dict]:
    """직전 산출물에서 경기 전에 실제 표시했던 추천만 보존한다."""
    path = path or (OUT / "picks_v2.json")
    try:
        document = load_artifact("picks_v2", path)
    except (ValueError, TypeError):
        return {}
    if document is None:
        return {}
    captured_at = document.get("generated_at")
    records = {}
    for game in [*(document.get("live") or []), *(document.get("past") or [])]:
        key = game.get("event_id") or event_id(game)
        existing = game.get("prediction_record")
        if existing:
            records[key] = existing
            continue
        snapshot, selected = game.get("decision_snapshot") or {}, game.get("추천") or {}
        if snapshot.get("action") != "market_reference" or not selected.get("selection_id"):
            continue
        records[key] = {
            "selection_id": selected.get("selection_id"),
            "offer_id": selected.get("offer_id"),
            "market": selected.get("market"), "label": selected.get("label") or "",
            "selection": selected.get("선택"), "odds": selected.get("배당"),
            "probability": (snapshot.get("probability") or {}).get("final"),
            "captured_at": snapshot.get("as_of") or captured_at,
            "result": "pending",
        }
    return records


def _withhold_unrecorded_prediction(game: dict, reason: str) -> None:
    """원장과 정확히 연결되지 않은 사전 선택은 가격만 남기고 공개를 막는다."""

    game["추천"] = None
    game.pop("decision_snapshot", None)
    game.pop("prediction_record", None)
    game.pop('market_recommendations', None)
    game.pop('market_prediction_record', None)
    game["prediction_revision_id"] = None
    game["prediction_status"] = "prediction_ledger_required"
    game["prediction_ledger_reason"] = reason
    game["_liveOddsChanged"] = True


def _attach_prediction_record(game: dict, records: dict[str, dict]) -> None:
    record = records.get(game.get("event_id") or event_id(game))
    snapshot = game.get("decision_snapshot") or {}
    requires_exact = (
        game.get("status") in ("경기전", "배당대기")
        and snapshot.get("action") == "market_reference"
    )
    if not record:
        if requires_exact:
            _withhold_unrecorded_prediction(game, "exact_prediction_revision_missing")
        return
    record = dict(record)
    if (
        requires_exact
        and record.get("prediction_snapshot_id") != snapshot.get("decision_id")
    ):
        _withhold_unrecorded_prediction(game, "prediction_revision_mismatch")
        return
    selected = next((option for option in game.get("options", [])
                     if option.get("selection_id") == record.get("selection_id")), None)
    hit = selected.get("적중") if selected else None
    is_ledger_settlement = (
        bool(record.get("prediction_snapshot_id"))
        and record.get("result") in {"hit", "miss", "void"}
    )
    if not is_ledger_settlement:
        if game.get("status") == "정산":
            record["result"] = "hit" if hit is True else "miss" if hit is False else "void"
            record["settled_at"] = game.get("date")
        else:
            record["result"] = "pending"
    game["prediction_record"] = record
    game.pop("_liveOddsChanged", None)
    game.pop("_liveOddsRecalculated", None)
    if requires_exact:
        game["prediction_revision_id"] = record.get("prediction_snapshot_id")
        game["prediction_status"] = "recorded_pregame"
    elif record:
        game["prediction_status"] = "recorded_pregame"
    if record.get("score_forecast"):
        game["score_forecast"] = record["score_forecast"]


def _settlement_outcome(game: dict, record: dict) -> dict | None:
    """Map the official result onto the exact selection stored pregame."""

    selected = next((
        option for option in game.get("options", [])
        if option.get("selection_id") == record.get("selection_id")
    ), None)
    if selected is None or selected.get("적중") is None:
        return None
    return {
        "result": "hit" if selected.get("적중") is True else "miss",
        "selection_id": record.get("selection_id"),
        "score": game.get("score"),
        "official_result": game.get("결과"),
    }


def _sync_prediction_runtime(
    runtime: PredictionRuntime,
    games: list[dict],
    *,
    observed_at: str,
) -> dict[str, int]:
    """Append changed pregame revisions, then settle the latest revision."""

    counts = {
        "predictions": 0, "settlements": 0, "skipped": 0,
        "withheld": 0, "errors": 0,
    }
    cutoff = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    for game in games:
        if game.get("status") not in ("경기전", "배당대기"):
            continue
        kickoff = _game_datetime(game)
        if kickoff is None:
            _withhold_unrecorded_prediction(game, "kickoff_parse_failed")
            counts["withheld"] += 1
            continue
        kickoff_at = kickoff_utc(kickoff)
        if cutoff >= datetime.fromisoformat(kickoff_at) - timedelta(minutes=30):
            _withhold_unrecorded_prediction(game, "prediction_after_freeze")
            counts["withheld"] += 1
            continue
        snapshot = game.get("decision_snapshot") or {}
        if not snapshot.get("decision_id"):
            # 스냅샷 생성이 실패해 빈 {} 가 들어오면, 원장 검증이 ValueError
            # (AI stage id)로 터져 발행 전체가 멈춘다(2026-09-04). 그 경기만 보류한다.
            _withhold_unrecorded_prediction(game, "invalid_decision_snapshot")
            counts["withheld"] += 1
            continue
        try:
            market_observed_at = snapshot.get("as_of") or observed_at
            result = runtime.record_pregame(
                game,
                kickoff=kickoff_at,
                market_observed_at=market_observed_at,
            )
            counts[
                "predictions" if result is not None and result.appended else "skipped"
            ] += 1
        except LedgerConflictError as exc:
            # 한 경기의 사전 결정이 원장의 기존 기록과 같은 id·다른 내용이면
            # append-only 원장이 재기록을 거부한다. 예전에는 여기서 예외를 다시
            # 던져 **발행 전체가 중단**됐고, 그 한 경기 때문에 picks_v2 가
            # 24시간 넘게 멈췄다(2026-09-04). 이제는 그 경기만 가격만 남기고
            # 건너뛴 뒤 나머지 경기는 정상적으로 발행한다.
            counts["errors"] += 1
            counts["withheld"] += 1
            print(
                f"예측 원장 충돌 — 이 경기만 건너뜀 {game.get('league')} "
                f"{game.get('home')}vs{game.get('away')}: {exc}"
            )
            _withhold_unrecorded_prediction(game, "ledger_conflict")
            continue
        except ValueError as exc:
            # ai_decision.validate_decision_snapshot 이 스냅샷 구조를 거부한 경우
            # (옛 스키마·잘못된 stage id 등). 한 경기 때문에 나머지 발행을 막지 않는다.
            counts["errors"] += 1
            counts["withheld"] += 1
            print(
                f"결정 스냅샷 검증 실패 — 이 경기만 건너뜀 {game.get('league')} "
                f"{game.get('home')}vs{game.get('away')}: {exc}"
            )
            _withhold_unrecorded_prediction(game, "invalid_decision_snapshot")
            continue
        except Exception as exc:  # noqa: BLE001
            # ⚠️ 최종 안전망. 그동안은 새 경기가 올라올 때마다 서로 다른 예외
            #    (LedgerConflictError·ValueError·ScoreForecastError·
            #    PredictionLedgerError 등)가 하나씩 최상위로 전파되어 발행
            #    전체가 rc=1 로 죽었고, 그때마다 예외 유형을 하나씩 잡는 패치를
            #    배포하는 일을 반복했다(2026-09-04). 이제는 경기 하나의 기록이
            #    어떤 이유로 실패하든 그 경기만 가격만 남기고 건너뛴 뒤 나머지
            #    경기는 정상적으로 발행한다. 실패 유형이 새로 생겨도 발행이
            #    멈추지 않는다.
            counts["errors"] += 1
            counts["withheld"] += 1
            print(
                f"예측 기록 실패 — 이 경기만 건너뜀 {game.get('league')} "
                f"{game.get('home')}vs{game.get('away')}: "
                f"{type(exc).__name__}: {exc}"
            )
            _withhold_unrecorded_prediction(game, "record_pregame_failed")
            continue

        exact = result.record if result is not None else runtime.prediction(snapshot.get("decision_id"))
        if exact is None:
            # 원장에 방금 기록한 개정본을 되찾지 못하면, 예전에는 예외를 던져
            # 발행 전체를 멈췄다. 이제는 그 경기만 보류하고 넘어간다.
            counts["errors"] += 1
            counts["withheld"] += 1
            print(
                f"기록 후 개정본 확인 실패 — 이 경기만 건너뜀 {game.get('league')} "
                f"{game.get('home')}vs{game.get('away')}"
            )
            _withhold_unrecorded_prediction(game, "revision_missing_after_append")
            continue
        game["prediction_revision_id"] = exact.get("snapshot_id")
        game["prediction_status"] = (
            "recorded_withhold"
            if snapshot.get("action") == "withhold"
            else "ledger_recorded_pending_ui"
        )

    ui_records = runtime.ui_records()
    for game in games:
        snapshot = game.get("decision_snapshot") or {}
        if (
            game.get("status") not in ("경기전", "배당대기")
            or snapshot.get("action") != "market_reference"
        ):
            continue
        record = ui_records.get(game.get("event_id") or event_id(game))
        if (
            record is None
            or record.get("prediction_snapshot_id") != snapshot.get("decision_id")
        ):
            # 게시된 결정이 원장의 정확한 개정본과 일치하지 않는 경우. 예전에는
            # 예외를 던져 발행 전체를 멈췄지만, 그 경기 하나만 보류하고 나머지는
            # 정상적으로 발행한다(2026-09-04).
            counts["errors"] += 1
            counts["withheld"] += 1
            print(
                f"게시 결정 불일치 — 이 경기만 건너뜀 {game.get('league')} "
                f"{game.get('home')}vs{game.get('away')}"
            )
            _withhold_unrecorded_prediction(game, "published_decision_mismatch")
            continue
        game["prediction_status"] = "recorded_pregame"
    for game in games:
        # 프로토 결과 수집은 선택지별 적중값을 먼저 채운 뒤 경기 상태를 한동안
        # ``결과확인``으로 남길 수 있다. 이때도 공식 적중값이 있으면 정산 가능하다.
        if game.get("status") not in ("정산", "결과확인"):
            continue
        key = game.get("event_id") or event_id(game)
        record = ui_records.get(key)
        outcome = _settlement_outcome(game, record) if record else None
        if outcome is None:
            continue
        try:
            result = runtime.settle_latest(
                key,
                expected_snapshot_id=record.get('prediction_snapshot_id'),
                outcome=outcome,
                settled_at=observed_at,
                source={
                    "name": "proto_official",
                    "round": game.get("round"),
                    "game_date": game.get("date"),
                },
            )
            counts["settlements" if result is not None else "skipped"] += 1
        except (LedgerCorruptionError, LedgerConflictError):
            raise
        except PredictionLedgerError as exc:
            counts["errors"] += 1
            print(
                f"예측 원장 정산 생략 {game.get('league')} "
                f"{game.get('home')}vs{game.get('away')}: {exc}"
            )
    return counts


def _sanitize_prediction_document(doc: dict, as_of: pd.Timestamp | None = None) -> dict:
    """종료·시작 경기의 사후 추천을 지우고 원장 없는 집계를 닫는다.

    수집기가 정산 결과를 늦게 반영해도 킥오프가 지난 순간부터 새 추천으로 보이지
    않아야 한다. 아직 경기 전인 ``live`` 항목은 그대로 보존한다.
    """
    now = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.now(tz="Asia/Seoul")
    if now.tzinfo is not None:
        now = now.tz_convert("Asia/Seoul").tz_localize(None)
    for game in doc.get("past", []):
        _remove_hindsight_prediction(game)
    for game in doc.get("live", []):
        kickoff = _game_datetime(game)
        if (game.get("status") in ("경기전", "배당대기")
                and kickoff is not None and kickoff <= now):
            game["status"] = "결과확인"
        if game.get("status") in ("정산", "결과확인"):
            _remove_hindsight_prediction(game)
    if doc.get("tally_status") not in {
        "prediction_ledger", "prediction_ledger_collecting",
    }:
        doc["tally"] = None
        doc["tally_status"] = "prediction_ledger_required"
    return doc


def _sanitize_existing_output() -> int:
    path = OUT / "picks_v2.json"
    doc = load_artifact("picks_v2", path)
    if doc is None:
        raise RuntimeError("picks_v2 artifact is missing from the runtime database")
    as_of = str(doc.get("generated_at") or datetime.now(timezone.utc).isoformat(timespec="seconds"))
    reconstructed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # 네트워크 재수집 없이도 예전 산출물의 모델 추천을 시장 기준 계약으로 이관한다.
    # 종료 경기는 아래 sanitizer가 곧 지우므로 경기 전 항목만 새 스냅샷을 만든다.
    for game in doc.get("live", []):
        if game.get("status") not in ("경기전", "배당대기"):
            continue
        annotate_options(game)
        if not game.get("options"):
            base = _unpublished_market_commentary(game.get("home", ""), game.get("away", ""))
            game["해설기본"] = base
            game["해설"] = with_player_context(
                base, game.get("home", ""), game.get("away", ""),
                game.get("sport", ""), game.get("선발"),
            )
            game["설명메타"] = {
                "kind": "deterministic",
                "affects_probability": False,
            }
        else:
            game["해설"] = None
            game["해설기본"] = None
            game["설명메타"] = {
                "kind": "structured_ui",
                "affects_probability": False,
            }
        game["판단"] = "시장 기준" if game.get("options") else "배당 미발표"
        game["추천"] = choose_market_reference(game.get("options", []))
        game["decision_snapshot"] = build_decision_snapshot(
            game,
            as_of=as_of,
            built_at=reconstructed_at,
            pre_registered=False,
            reconstructed_at=reconstructed_at,
            explanation_kind=(game.get("설명메타") or {}).get("kind", "deterministic"),
        )
    doc["decision_schema"] = "decision-snapshot-v2"
    doc["decision_manifest"] = decision_manifest()
    doc["warning"] = (
        "경기별 선택은 검증된 AI 우위가 아니라 Shin 시장확률 기준의 비교 후보입니다. "
        "구조 모델과 선수 정보 AI는 연구·설명 단계로 분리되어 최종 확률을 바꾸지 않습니다. "
        "정산 적중률은 경기 전에 저장된 추천 원장만 집계합니다."
    )
    _sanitize_prediction_document(doc)
    persist_artifact("picks_v2", doc, path)
    print(f"사후 추천 제거: {path}")
    return 0


def main() -> int:
    global _CONTEXT_STORE
    legacy_predictions = _recorded_predictions()
    prediction_runtime = PredictionRuntime(PREDICTION_LEDGER)
    # One busy moment of another writer used to withhold one game. The sync now
    # locks once for all games, so wait for that writer instead.
    prediction_runtime.ledger.lock_timeout = 60.0
    # Stop on a broken ledger before any network work; the sync reads it again.
    prediction_runtime.record_count()
    probability_artifact = _load_probability_artifact()
    st = team_lambdas()
    sess = _session()
    season = datetime.now().year
    _CONTEXT_STORE = ContextStore(year=season)
    # 최근폼·상대전적·줄글 해설 — 예전엔 generate_picks 가 '승패 2-way' 에만 붙였다.
    # 그래서 언더오버·핸디캡·컵대회 경기는 해설이 **아예 만들어지지 않았다.**
    # ⚠️ season 을 안 넘기면 4년치가 누적된다 (LG 300승 212패 · 시즌 맞대결 32승 24패).
    #    "최근 폼" 이라는 말이 무의미해진다.
    hist = load_history()
    now_for_forms = pd.Timestamp.now(tz="Asia/Seoul").tz_localize(None)
    FORMS, H2H = build_forms(hist, season=season, as_of=now_for_forms)
    STARTERS = starters(refresh=True)
    STARTER_FORM = _load_starter_form()
    if STARTER_FORM is not None:
        print(f"KBO 선발 xFIP 조회기 로드 — 투수 {len(STARTER_FORM._apps):,}명")
    else:
        print("KBO 선발 xFIP 조회기 없음 — 팀 λ 만 사용")
    LINEUPS = lineup_profiles()
    TIERS = team_tiers()
    SHOTFORM = shot_form()
    # ⚠️ build_forms 는 (리그, 팀) 키다 → 컵대회는 폼이 비어 있고, 그러면 해설이
    #    "이번 시즌 기록이 충분히 쌓이지 않았다" 를 양 팀에 대해 두 번 말한 뒤
    #    "53% 우세" 라고 단정하는 자기모순 문장이 된다. 실제로 그랬다.
    #    λ 때와 같은 처리 — 그 팀이 **가장 많이 뛴 리그의 폼**을 끌어온다.
    #    (부산아이는 한국FA컵 3경기지만 K리그2 에 20경기가 있다)
    FORM_BY_TEAM: dict = {}
    for (lg_, tm_), fm_ in FORMS.items():
        n_ = fm_.w + fm_.l + fm_.d
        cur = FORM_BY_TEAM.get(tm_)
        if cur is None or n_ > cur[0]:
            FORM_BY_TEAM[tm_] = (n_, fm_)
    FORM_BY_TEAM = {k: v[1] for k, v in FORM_BY_TEAM.items()}
    # 상대전적도 같은 이유로 리그를 가리지 않고 찾는다
    H2H_ANY: dict = {}
    for k_, v_ in H2H.items():
        if len(k_) == 3:
            H2H_ANY.setdefault((k_[1], k_[2]), (k_[0], v_))
    have = _archive_rounds(season)
    published = load_artifact("picks_v2", OUT / "picks_v2.json") or {}
    known_rounds = [int(value) for value in published.get("rounds", [])
                    if str(value).isdigit()]
    hints = [max(have) - 3] if have else []
    if known_rounds:
        hints.append(max(known_rounds) - 3)
    live_hint = max(hints) if hints else probe_latest_round(sess, season) - 3
    live = find_live_rounds(sess, season, max(1, live_hint))
    # 원천의 일시적 빈 응답을 실제 발매 종료로 오인해 예정 경기를 전부 지우지 않는다.
    # find_live_rounds 자체가 재시도를 하지만, 그래도 비면 한 번 더 크게 쉬고
    # 재시도한다. 여기서 빈 목록을 그대로 받아들이면 24시간 넘게 낡은 예정 경기가
    # 사이트에 남는다(2026-09-04 장애).
    if not live:
        time.sleep(30)
        live = find_live_rounds(sess, season, max(1, live_hint))
    # ⚠️ wisetoto 가 이 프로세스만 계속 제한하면 find_live_rounds 가 비어 온다.
    #    그때도 odds_live 가 60초마다 유지하는 live_odds 산출물의 회차 목록을 믿는다
    #    (odds_live 는 다음 회차까지 직접 확인하므로 오늘 새로 열린 회차를 잡는다).
    live_odds = load_artifact("live_odds", OUT / "live_odds.json") or {}
    live_odds_rounds = [int(v) for v in live_odds.get("rounds", []) if str(v).isdigit()]
    round_years = _round_years(live_odds, published)
    del live_odds
    live = sorted(set(live) | set(live_odds_rounds))
    if not live and not known_rounds and _published_future_exists(season):
        return _enrich_published_only(_CONTEXT_STORE, prediction_runtime)
    recent = [r for r in have[-3:] if r not in live]
    # 알려진 열린 회차(DB·직전 산출물)를 항상 대상에 포함해, 발매 감지가 부분적으로
    # 실패해도 그 회차의 경기는 갱신되게 한다.
    rounds = sorted(set(live) | set(recent) | set(known_rounds))
    print(f"대상 회차: 발매중 {live} + 최근 {recent} + 알려진 {known_rounds}")

    games: dict = {}
    _now = pd.Timestamp.now()
    for rnd in rounds:
        round_year = round_years.get(rnd, season)
        for r in (_fetch(sess, round_year, rnd) or []):
            # 며칠 뒤 경기는 이번 주기에 건너뛴다. 날짜가 가까워지면 다음 주기에
            # 들어온다. 이게 없으면 회차 105(4일치) 하나로 발행이 15분을 넘긴다.
            _kx = _game_datetime({"year": round_year, "round": rnd, "date": r.date_text})
            if _kx is not None and (_kx - _now).total_seconds() > PUBLISH_HORIZON_DAYS * 86400:
                continue
            # ⚠️ 배당이 아직 안 나온 회차를 통째로 버리고 있었다.
            #    프로토는 **경기 목록을 먼저 열고 배당을 나중에 붙인다.**
            #    실측 2026-07-29: 회차 90 의 697행이 전부 odds=[] · n_way=0 이라
            #    '앞으로 있을 경기' 가 사이트에 하나도 안 보였다.
            #    배당이 없어도 대진·최근폼·해설은 보여줄 수 있다.
            if r.is_void:
                continue
            if not r.odds or not r.overround:
                if r.result in UNPLAYED:
                    ht0, at0 = clean(r.home), clean(r.away)
                    lam0 = _fixture_lambdas(
                        st,
                        year=round_year,
                        round_no=rnd,
                        date_text=r.date_text,
                        league=r.league,
                        home=ht0,
                        away=at0,
                        sport=r.sport,
                        tiers=TIERS,
                        starters=STARTERS,
                        starter_form=STARTER_FORM,
                    )
                    k0 = f"{r.league}|{ht0}|{at0}|{r.date_text}"
                    if k0 not in games:
                        games[k0] = {
                            "year": round_year, "round": rnd, "date": r.date_text, "league": r.league,
                            "sport": r.sport, "home": ht0, "away": at0,
                            **_lambda_fields(lam0),
                            "no_model": lam0 is None,
                            "no_odds": True,          # 배당 미발표
                            "status": "배당대기", "options": []}
                continue
            if not (1.0 <= r.overround <= 1.40):
                continue
            ht, at = clean(r.home), clean(r.away)
            lam = _fixture_lambdas(
                st,
                year=round_year,
                round_no=rnd,
                date_text=r.date_text,
                league=r.league,
                home=ht,
                away=at,
                sport=r.sport,
                tiers=TIERS,
                starters=STARTERS,
                starter_form=STARTER_FORM,
            )
            # ⚠️ 여기서 continue 하면 **컵대회가 통째로 사라진다.**
            #    λ 키가 (리그, 팀) 이라 한국FA컵·UCL 처럼 경기 수가 적은 대회는
            #    8경기 문턱을 영영 못 넘는다. FC서울은 K리그1 에 20경기가 있는데도
            #    (한국FA컵, FC서울) 로는 4경기뿐이라 탈락했다.
            #    실측 2026-07-29: 363건 중 138건(38%)이 이렇게 조용히 버려졌고
            #    한국FA컵 64건은 **전부** 빠졌다.
            #    → 모델 확률만 비우고 경기 자체는 내보낸다. 배당·등급은 모델이 필요 없다.
            nw = r.n_way
            line = None
            if r.market_family in ("언더오버", "핸디캡"):
                m0 = _LINE.search(str(r.market_label))
                if not m0:
                    continue
                line = float(m0.group(1))
            pm = None
            M = _safe_matrix(r.sport, lam[0], lam[1]) if lam else None
            if M is not None:
                pm = _sane(market_probs(M, r.sport, r.market_family, nw, line))
            if pm is not None and len(pm) != len(r.odds):
                pm = None
            if pm is None:
                pm = [None] * len(r.odds)      # 모델 없음 — 배당·등급만 보여준다

            names = SEL_NAMES.get((r.market_family, nw), tuple(f"sel{i}" for i in range(nw)))
            canonical_winner = winner_index(nw, r.result)
            settled = canonical_winner is not None
            unknown_result = r.result not in UNPLAYED and r.result != "" and not settled

            # ⭐ 경기 단위로 묶는다 — 같은 경기가 여러 상품으로 중복 발매되므로
            gkey = f"{r.league}|{ht}|{at}|{r.date_text}"
            g = games.setdefault(gkey, {
                "year": round_year, "round": rnd, "date": r.date_text, "league": r.league,
                "sport": r.sport, "home": ht, "away": at,
                **_lambda_fields(lam),
                "no_model": lam is None,
                "status": ("정산" if settled else
                           ("결과확인" if unknown_result else "경기전")),
                "score": None, "결과": None,
                "options": []})
            g.pop("no_odds", None)
            row_single = _carry_single_eligible(g, r)
            if settled:
                g["status"] = "정산"
                # 점수·승패는 경기당 한 번만 잡으면 된다. 여러 마켓 행 중
                # 점수를 믿을 수 있는 행(SCORE_OK)이 나올 때 채운다.
                if g.get("score") is None:
                    sc = score_of(r.home, r.away, r.market_family)
                    if sc:
                        g["score"] = sc
                if g.get("결과") is None and r.market_family in ("승패", "승무패"):
                    g["결과"] = r.result
            elif unknown_result and g["status"] != "정산":
                g["status"] = "결과확인"
            elif g["status"] == "배당대기":
                g["status"] = "경기전"

            # ⚠️ 예전엔 (1/o)/ov, 즉 multiplicative devig 였다 — 마진이 모든
            #    선택지에 같은 비율로 얹혀 있다는 가정이다. 실측은 그렇지 않다:
            #    마진이 배당을 따라 단조 증가한다(1.0-1.3 에서 8.7% → 5.0+ 에서 35.9%,
            #    236,637 선택지). 균등이 아니므로 multiplicative 는 **역배 확률을
            #    부풀린다** — 배당 6.6 에서 실측 9.71% 를 13.18% 로, 36% 과대평가했다.
            #
            #    실제 발매 배당 1,129건에 4종을 걸어 실측 참확률((1+ROI)/배당)과
            #    대조한 결과(devig_pick.py):
            #        multiplicative  오차 0.619%p · 역배편향 +1.006%p
            #        additive        0.716%p · −0.670%p
            #        power           1.208%p · −0.972%p   (과교정)
            #        shin            0.613%p · −0.304%p   ← 채택
            #    shin 은 시장에 내부정보 보유자가 비율 z 만큼 있다고 보는 모형이라
            #    역배에 마진이 더 얹히는 현상을 구조적으로 설명한다.
            #
            #    ⚠️ 그래도 5.0+ 는 실측 −35.90% 로 어떤 devig 으로도 다 설명되지 않는다.
            #       그 구간은 등급 D 로 픽에서 이미 걸러진다(lessBadPick 은 확률이
            #       아니라 실측 ROI 로 고른다). 여기서 고치는 건 **표시값의 정직함**이다.
            p_market = market_probabilities(list(r.odds))
            for i, (p, o) in enumerate(zip(pm, r.odds)):
                p_mkt = p_market[i]
                gap = (None if p is None else abs(p - p_mkt))
                g["options"].append({
                    "market": r.market_family, "n_way": nw,
                    "label": r.market_label or "", "line": line,
                    "선택": names[i] if i < len(names) else str(i),
                    "배당": round(o, 2),
                    "모델확률": (None if p is None else round(p, 4)),
                    "시장확률": round(p_mkt, 4),
                    # 운영 EV가 아니다. 검증 전 구조 모델을 진단하기 위한 shadow 값이다.
                    # 레거시 소비자를 위해 키는 유지하되 연구 전용임을 같은 객체에 명시한다.
                    "예상손익": (None if p is None else round(p * o - 1, 4)),
                    "연구전용": True,
                    "괴리": (None if gap is None else round(gap, 4)),
                    "게임번호": r.game_no,
                    "single_eligible": row_single,
                    "적중": (None if not settled else _hit(nw, r.result, i)),
                })

    # 회차 대상은 있었는데 한 경기도 못 받았다면 wisetoto 전면 장애다. 빈 목록을
    # 발행해 사이트를 통째로 비우지 말고, 기존 예정 경기를 보존한다.
    if not games and _published_future_exists(season):
        print("⚠️ 대상 회차에서 경기를 하나도 받지 못함 — 기존 산출물 보존")
        return _enrich_published_only(_CONTEXT_STORE, prediction_runtime)

    # ---- 경기별 운영 선택 하나 고르기
    # 구조 모델은 연구값일 뿐이다. 운영 선택은 오직 Shin 시장확률과 안전 정책으로
    # 고르고, AI가 실제로 무엇을 썼는지는 decision_snapshot에 한 번만 기록한다.
    # 모든 배당·팀·선수 자료를 읽은 뒤 확률 입력 컷오프를 고정한다. 생성기 시작 시각을
    # 쓰면 나중에 읽은 자료가 과거에 이미 관측된 것처럼 보이는 시간 누수가 생긴다.
    feature_cutoff_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    from fixed_tipster_hybrid import load_votes
    tipster_votes = load_votes(feature_cutoff_at) if any(g.get("sport") in {"bs", "bk", "sc", "vl"} for g in games.values()) else []

    def _snapshot(game: dict) -> dict:
        try:
            return build_decision_snapshot(
                game,
                as_of=feature_cutoff_at,
                tipster_votes=tipster_votes,
                built_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                pre_registered=False,
                explanation_kind=(game.get("설명메타") or {}).get("kind", "deterministic"),
                probability_artifact=probability_artifact,
            )
        except Exception as exc:                        # noqa: BLE001
            # 한 경기의 스냅샷 생성이 실패해도 전체 발행을 멈추지 않는다.
            # 빈 스냅샷을 남기면 _sync_prediction_runtime 이 그 경기를 보류한다.
            print(f"결정 스냅샷 생성 실패 — 이 경기만 보류 {game.get('league')} "
                  f"{game.get('home')}vs{game.get('away')}: "
                  f"{type(exc).__name__}: {exc}", flush=True)
            game["추천"] = None
            return {}

    out = []
    for g in games.values():
      try:
        annotate_options(g)
        attach_score_forecast(g)
        if g.get("no_odds") and not g["options"]:
            matrix = (None if g.get("no_model")
                      else _safe_matrix(g["sport"], g["lam_home"], g["lam_away"]))
            if matrix is not None:
                h0, _, a0 = p_win(matrix)
                g["홈승률"] = round(h0 / (h0 + a0), 4) if h0 + a0 > 0 else None
            else:
                g["홈승률"] = None
            g["판단"] = "배당 미발표"
            g["추천"] = None
            g["선택지수"] = 0
            _attach_story(g, FORMS, H2H, STARTERS, FORM_BY_TEAM, H2H_ANY, LINEUPS, SHOTFORM)
            g["decision_snapshot"] = _snapshot(g)
            out.append(g)
            continue

        # 모델이 없는 경기에도 시장 기준 비교 후보는 만들 수 있다. 다만 AI 추천으로
        # 부르지 않고 구조 모델이 없다는 사실을 snapshot에 그대로 남긴다.
        if g.get("no_model"):
            g["홈승률"] = None
            g["연구판단"] = "구조 모델 없음"
            g["판단"] = "시장 기준"
            g["추천"] = choose_market_reference(g["options"])
            g["선택지수"] = len(g["options"])
            if g["status"] not in ("정산", "결과확인"):
                _attach_story(g, FORMS, H2H, STARTERS, FORM_BY_TEAM,
                              H2H_ANY, LINEUPS, SHOTFORM, narrative=False)
            g["decision_snapshot"] = _snapshot(g)
            out.append(g)
            continue

        matrix = _safe_matrix(g["sport"], g["lam_home"], g["lam_away"])
        if matrix is None:
            # λ가 이상해 구조 모델을 못 만든다. 배당·해설은 그대로 내보낸다.
            g["홈승률"] = None
            g["연구판단"] = "구조 모델 없음"
            g["판단"] = "시장 기준"
            g["추천"] = choose_market_reference(g["options"])
            g["선택지수"] = len(g["options"])
            if g["status"] not in ("정산", "결과확인"):
                _attach_story(g, FORMS, H2H, STARTERS, FORM_BY_TEAM,
                              H2H_ANY, LINEUPS, SHOTFORM, narrative=False)
            g["decision_snapshot"] = _snapshot(g)
            out.append(g)
            continue
        h, _, a = p_win(matrix)
        p_home = h / (h + a) if h + a > 0 else 0.5
        g["홈승률"] = round(p_home, 4)
        g["연구판단"] = ("박빙" if 0.45 <= p_home <= 0.55
                       else ("홈 근소" if p_home < 0.60 else "홈 우세")
                       if p_home > 0.55
                       else ("원정 근소" if p_home > 0.40 else "원정 우세"))
        g["판단"] = "시장 기준"
        g["추천"] = choose_market_reference(g["options"])
        g["선택지수"] = len(g["options"])
        if g["status"] not in ("정산", "결과확인"):
            _attach_story(g, FORMS, H2H, STARTERS, FORM_BY_TEAM,
                          H2H_ANY, LINEUPS, SHOTFORM, narrative=False)
        g["decision_snapshot"] = _snapshot(g)
        out.append(g)
      except Exception as exc:  # noqa: BLE001
        # ⚠️ 경기 하나의 후보·해설·구조 처리가 어떤 이유로든 실패해도 발행
        #    전체를 멈추지 않는다. 그 경기만 결과 목록에서 빼고 나머지는
        #    정상적으로 발행한다(2026-09-04). 새 실패 유형이 생겨도 여기서
        #    흡수되므로, 예외 유형마다 패치를 배포하던 반복이 끝난다.
        print(f"경기 처리 실패 — 이 경기만 제외 {g.get('league')} "
              f"{g.get('home')}vs{g.get('away')}: "
              f"{type(exc).__name__}: {exc}", flush=True)
        continue

    # 시간순 정렬
    if _STORY_FAIL:
        print(f"🔴 해설 생성 실패 {len(_STORY_FAIL)}건 — 예: {_STORY_FAIL[0]}")
    n_story = sum(1 for g in out if g.get("해설"))
    print(f"해설 {n_story}/{len(out)}건")
    commentary_llm.flush()      # 캐시 저장 + 이번 주기 호출/적중 요약

    out.sort(key=lambda g: (g["date"], g["home"]))
    import starter_out
    # The pick recorded below may depend on this news.
    starter_out.attach_recent({"live": [g for g in out if g["status"] != "정산"], "past": [g for g in out if g["status"] == "정산"]})
    # Outside a session every append verifies and decodes the complete ledger
    # again beside the runtime's own copy. Verify it once and share that copy.
    with prediction_runtime.settlement_session():
        ledger_sync = _sync_prediction_runtime(
            prediction_runtime,
            out,
            observed_at=feature_cutoff_at,
        )
    ledger_predictions = prediction_runtime.ui_records()
    market_predictions = prediction_runtime.market_records()
    from multi_market_recommendations import performance as market_performance
    prior_predictions = {**legacy_predictions, **ledger_predictions}
    for game in out:
        market_record = market_predictions.get(game.get('event_id') or event_id(game))
        if market_record is not None:
            game['market_prediction_record'] = market_record
        _attach_prediction_record(game, prior_predictions)
    past_g = [g for g in out if g["status"] == "정산"]
    unresolved_g = [g for g in out if g["status"] == "결과확인"]

    # 현재 전체 기록으로 다시 계산한 과거 모델값은 사전 예측이 아니다. 정산 결과와
    # 당시 시장 배당은 남기되 추천·모델 확률·해설을 제거해 UI가 다시 조합하지 못하게 한다.
    for game in [*past_g, *unresolved_g]:
        _remove_hindsight_prediction(game)

    live_g = [g for g in out if g["status"] in ("경기전", "배당대기", "결과확인")]

    # 불변 원장에 경기 전에 저장되고 공식 정산까지 연결된 최신 revision만 집계한다.
    # 기존 picks_v2에서 복원한 레거시 기록은 원장 성적으로 섞지 않는다.
    tally = tally_prediction_records(ledger_predictions)
    ledger_record_count = prediction_runtime.record_count()
    tally_status = (
        "prediction_ledger" if tally is not None
        else "prediction_ledger_collecting" if ledger_record_count
        else "prediction_ledger_required"
    )

    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    doc = {
        "generated_at": generated_at,
        "rounds": rounds, "live": live_g, "past": past_g, "tally": tally,
        "tally_status": tally_status,
        "prediction_performance": performance_index(ledger_predictions),
        "prediction_pipeline": {
            "ledger_schema": "pregame-prediction-ledger-v1",
            "ledger_records": ledger_record_count,
            "sync": ledger_sync,
            "score_forecast": "shadow_only",
            "probability_artifact": (
                "loaded_fail_closed" if probability_artifact is not None
                else "absent_market_baseline"
            ),
            "minimum_pristine_predictions_for_promotion": 300,
        },
        "note": ("승패/승무패와 언더오버·핸디캡을 상품별로 구분합니다. 같은 상품의 경기 전 유효 픽스터 투표가 있으면 "
                 "최다 득표 방향을 선택하고, 없으면 시장 최유력으로 표시합니다. 동률·자료 장애·정산 규칙 미확인은 보류합니다."),
        "warning": ("프로토 마진을 넘은 모델은 없어 모델 선택은 패스로 기록합니다. "
                    "구조 모델과 선수 정보 AI는 연구·설명 단계로 분리되어 최종 확률을 바꾸지 않습니다. "
                    "정산 적중률은 경기 전에 저장된 추천 원장만 집계합니다. "
                    "스코어 전망은 아직 추천 확률을 바꾸지 않는 연구값입니다."),
        "market_recommendation_performance": market_performance(market_predictions),
        "decision_schema": "decision-snapshot-v2",
        "decision_manifest": decision_manifest(),
    }
    from featured_pick import attach as attach_featured
    attach_featured(doc, prediction_runtime.featured_records())
    from game_pick import attach as attach_game_picks
    attach_game_picks(doc, prediction_runtime.game_pick_records())
    import absence_news
    import futurepick_previews
    absence_news.attach_recent(doc)
    futurepick_previews.attach_recent(doc, prediction_runtime.game_pick_records())
    _sanitize_prediction_document(doc)
    deduplicate_game_sections(doc)
    persist_artifact("picks_v2", doc, OUT / "picks_v2.json")
    print(f"\n경기 {len(out)} (예정 {len(live_g)} / 정산 {len(past_g)})")
    if tally and tally["n"] and tally["roi"] is not None:
        print(f"정산 추천 성적: {tally['wins']}/{tally['n']} "
              f"({tally['hit_rate']:.1%}) · 수익률 {tally['roi']:+.2%}")
    print("저장: runtime artifact picks_v2")
    for g in live_g[:5]:
        b = g["추천"]
        if b:
            print(f"  {g['date']} {g['league']} {g['home']}vs{g['away']} "
                  f"[{g['판단']}] → {b['market']} {b['label']} {b['선택']} "
                  f"@{b['배당']} 시장확률 {b['시장확률']:.1%}")
    return 0


def _hit(nw: int, result: str, i: int) -> bool | None:
    winner = winner_index(nw, result)
    return None if winner is None else winner == i


if __name__ == "__main__":
    # ⚠️ --selftest 는 main() **앞에서** 분기해야 한다. 뒤에 두면 영영 안 돈다.
    if "--selftest" in sys.argv:
        raise SystemExit(_selftest())
    if "--sanitize-existing" in sys.argv:
        raise SystemExit(_sanitize_existing_output())
    raise SystemExit(main())
