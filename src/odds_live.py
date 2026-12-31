"""실시간 배당 — 화면의 배당이 한 시간씩 낡지 않게 한다.

왜 필요했나
-----------
배당은 `generate_v2` 가 **산출물 갱신 때만** 긁는다. 그 주기를 6시간에서 1시간으로
줄였지만 여전히 최대 한 시간 낡는다. 2026-08-13 실측: 화면에 뜬 배당 231건 중
**73건(32%)** 이 원천과 달랐다(예: 토론블루vs보스레드 승패 화면 2.17/1.48 → 원천 2.37/1.40).

`snapshot.py` 가 15분마다 배당을 모으고는 있지만 그건 연구용 아카이브
(`odds_timeseries_*.csv`)로 가고 화면에는 오지 않는다.

이 프로젝트엔 이미 같은 문제를 푼 전례가 있다 — **실시간 점수**다.
git push(30분)로는 3분 주기를 못 나르니 머신이 그 파일만 직접 서빙한다.
배당도 같은 경로로 뺀다. 3분마다 커밋하면 하루 300커밋으로 레포가 망가진다.

무엇을 하나
-----------
발매 중인 회차의 배당만 긁어 **작은 JSON 하나**로 떨군다. CSV 를 읽지 않고
계산도 하지 않으므로 가볍다(무거운 PUBLISH 와 분리한 이유가 그거다).

    docs/data/live_odds.json   {"generated_at":…, "odds": {"95": {"1923": [1.89, 1.95]}}}

화면은 picks_v2.json 의 배당 위에 이 값을 덮어쓴다. 없으면 원래 값을 쓴다.

    python src/odds_live.py             # 1회
    python src/odds_live.py --loop 300  # 5분마다
"""
from __future__ import annotations

from copy import deepcopy
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from snapshot import find_live_rounds, _fetch, _fetch_observation, UNPLAYED  # noqa: E402
from wisetoto import CACHE, _session, get_current_round, proto_seasons  # noqa: E402
from runtime_db import (export_site_artifacts, load_artifact,  # noqa: E402
                        persist_artifact, database_enabled, RuntimeDatabase)
from live_market_refresh import refresh_once           # noqa: E402
from devig import market_probabilities                  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data" / "live_odds.json"
PICKS = ROOT / "docs" / "data" / "picks_v2.json"
LINE = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _clean_team(value: str) -> str:
    text = re.sub(r"^\s*-?\d+(?:\.\d+)?\s+", "", str(value or "").strip())
    return re.sub(r"\s+-?\d+(?:\.\d+)?\s*$", "", text).strip()


def _start_hint(season: int) -> int:
    """훑기 시작할 회차. 아카이브에 있는 최신 회차에서 조금 앞으로 물러선다."""
    if database_enabled():
        have = [int(name.rsplit(":", 1)[1]) for name in
                RuntimeDatabase().document_names(f"archive:{season}:")]
        return max(1, max(have) - 3) if have else 1
    d = CACHE / str(season)
    have = sorted(int(p.stem.replace(".html", "")) for p in d.glob("*.html.gz")) \
        if d.exists() else []
    return max(1, (max(have) - 3) if have else 1)


FULL_SCAN_EVERY = 720          # 초. 12개 회차 전체 스캔은 이 간격으로만.


def _recent_scan_rounds(previous_odds: dict | None) -> list[int] | None:
    """직전 산출물의 회차 목록이 아직 신선하면 재사용한다.

    odds_live 는 60초마다 도는데 매번 12개 회차를 훑으면 분당 20건이 넘는
    요청이 wisetoto 로 나가 IP 가 차단된다(2026-09-04 장애). 회차 구성은
    자주 바뀌지 않으므로 전체 스캔은 FULL_SCAN_EVERY 간격으로만 한다.
    """
    if not previous_odds:
        return None
    try:
        stamp = datetime.fromisoformat(
            str(previous_odds.get("generated_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    age = (datetime.now(timezone.utc) - stamp).total_seconds()
    cached = [int(v) for v in previous_odds.get("rounds", []) if str(v).isdigit()]
    return cached if (0 <= age < FULL_SCAN_EVERY and cached) else None


def collect(previous_picks: dict | None = None,
            previous_odds: dict | None = None, *, price_windows=None) -> dict:
    sess = _session()

    def fetch(year, rnd):
        if price_windows is None:
            return _fetch(sess, year, rnd)
        observation = _fetch_observation(sess, year, rnd)
        if observation is None:
            return None
        rows, received, body = observation
        try:
            price_windows.observe(year, rnd, rows, received, body)
        except Exception as exc:  # Research evidence must not block odds publishing.
            print(f"  [{year}-{rnd}] K리그 배당 원본 보존 실패: {type(exc).__name__}", flush=True)
        return rows

    now = datetime.now(timezone(timedelta(hours=9)))
    if _around_new_year(now):
        seasons = _rounds_around_new_year(sess, fetch, proto_seasons(now), previous_odds)
        return _document(fetch, seasons)
    season = now.year
    hint = _start_hint(season)
    # 운영에서는 회차 HTML 캐시를 쓰지 않는다. 캐시가 비었다고 1회차부터
    # 12개만 훑으면 100회차대의 현재 발매에 영원히 도달하지 못한다.
    known_rounds = [int(value) for value in (previous_picks or {}).get("rounds", [])
                    if str(value).isdigit()]
    if known_rounds:
        # 볼륨에 일부 옛 캐시만 남아 있는 경우도 DB 회차보다 뒤로 물러나지 않는다.
        # Research archives can contain future rounds (production had 175 while
        # current sales were 122/123). They are not a live discovery watermark.
        hint = max(1, max(known_rounds) - 3)

    cached = _recent_scan_rounds(previous_odds)
    if cached is not None:
        rounds = list(cached)
        print(f"  회차 스캔 생략 — 직전 {cached} 재사용", flush=True)
    else:
        rounds = find_live_rounds(sess, season, hint)

    # 발매 감지가 놓치거나 스캔을 건너뛴 회차를 직접 확인한다. picks_v2 가 아는
    # 회차뿐 아니라 그 **바로 다음 두 회차**도 확인해, 갓 열린 회차(오늘 저녁 경기가
    # 여기 있을 수 있다)를 wisetoto 제한 중에도 요청 몇 건으로 잡는다.
    # picks retains historical rounds for frozen predictions. Re-fetching all
    # of them on every poll made 101..122 take over ten minutes on the worker.
    # Keep the latest neighbours plus every explicitly active previous round;
    # historical settlement has its own collector and is not discarded here.
    probe = set(sorted(set(known_rounds))[-3:])
    probe.update(int(value) for value in (previous_odds or {}).get("rounds", [])
                 if str(value).isdigit())
    if known_rounds:
        probe |= {max(known_rounds) + 1, max(known_rounds) + 2}
    if rounds:
        probe |= {max(rounds) + 1}
    for known in sorted(probe - set(rounds)):
        try:
            rows = fetch(season, known)
        except Exception as e:                          # noqa: BLE001
            print(f"  [{season}-{known}] 회차 확인 오류 {type(e).__name__}: {e}",
                  flush=True)
            continue
        if rows and any(r.result in UNPLAYED for r in rows):
            rounds.append(known)
            print(f"  발매중(직접 확인): {season}-{known}회차", flush=True)
    rounds = sorted(set(rounds))
    if not rounds:
        print(f"  [{season}] 발매 회차를 찾지 못함 — hint={hint} "
              f"· known={known_rounds}", flush=True)
    return _document(fetch, {rnd: season for rnd in rounds})


def _around_new_year(now) -> bool:
    """회차 번호가 1로 돌아간 뒤 전년도 번호가 화면 자료에서 사라질 때까지."""
    return (now.month, now.day) >= (12, 25) or now.month <= 2


def _rounds_around_new_year(sess, fetch, years: list[int], previous_odds: dict | None) -> dict[int, int]:
    """연말연시의 {발매 회차: 연도}. 회차 번호가 1로 돌아가 번호만으로는 이어 찾을 수 없다."""
    before = {int(rnd): int(year) for rnd, year in ((previous_odds or {}).get("seasons") or {}).items()}
    before = before or {int(rnd): min(years) for rnd in (previous_odds or {}).get("rounds") or []}
    found: dict[int, int] = {}
    for year in years:
        probe = {rnd for rnd, season in before.items() if season == year}
        try:
            current = get_current_round(year, sess)
        except Exception as e:                          # noqa: BLE001
            print(f"  [{year}] 현재 회차 확인 오류 {type(e).__name__}", flush=True)
            current = None
        if current:
            probe |= {rnd for rnd in (current[0] - 1, current[0], current[0] + 1) if rnd >= 1}
        for rnd in sorted(probe):
            try:
                rows = fetch(year, rnd)
            except Exception as e:                      # noqa: BLE001
                print(f"  [{year}-{rnd}] 회차 확인 오류 {type(e).__name__}", flush=True)
                continue
            # 방금 끝난 회차도 마지막 결과가 정산에 닿도록 다음 회차까지 유지한다.
            closing = rnd in before and current is not None and rnd >= current[0] - 1
            if rows and (closing or any(r.result in UNPLAYED for r in rows)):
                found[rnd] = year
                print(f"  발매중: {year}-{rnd}회차", flush=True)
    return found


def _document(fetch, seasons: dict[int, int]) -> dict:
    rounds = sorted(seasons)
    odds: dict[str, dict[str, list[float]]] = {}
    markets: dict[str, dict[str, dict]] = {}
    n = 0
    for rnd in rounds:
        try:
            rows = fetch(seasons[rnd], rnd)
        except Exception as e:                          # noqa: BLE001
            print(f"  [{seasons[rnd]}-{rnd}] 오류 {type(e).__name__}: {e}", flush=True)
            continue
        if not rows:
            continue
        # ⚠️ 배당이 아직 안 붙은 행(odds=[])은 넣지 않는다. 넣으면 화면이
        #    멀쩡한 값을 빈 값으로 덮어써 오히려 나빠진다.
        priced = [r for r in rows if r.odds]
        bucket = {str(r.game_no): [round(o, 2) for o in r.odds] for r in priced}
        if bucket:
            odds[str(rnd)] = bucket
            markets[str(rnd)] = {
                str(r.game_no): {
                    "game_no": str(r.game_no), "date": r.date_text,
                    "sport": r.sport, "league": r.league,
                    "home": _clean_team(r.home), "away": _clean_team(r.away),
                    "market": r.market_family, "label": r.market_label or "",
                    "n_way": r.n_way, "odds": [round(o, 2) for o in r.odds],
                    "result": r.result,
                    "single_eligible": getattr(r, "single_eligible", False) is True,
                }
                for r in priced
            }
            n += len(bucket)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rounds": rounds,
        "seasons": {str(rnd): seasons[rnd] for rnd in rounds},
        "n": n,
        "odds": odds,
        # 가격만 보내면 기존 picks 문서가 options=[]인 경기를 복구할 수 없다.
        # 최소 경기·마켓 메타데이터를 함께 보내 브라우저와 경량 게시기가 현재
        # 발매 행에서 선택지를 재구성할 수 있게 한다.
        "markets": markets,
    }


def _line(label: object) -> float | None:
    match = LINE.search(str(label or ""))
    return float(match.group()) if match else None


def _history_entry(observed_at: str, market: object, label: object,
                   odds: list[object]) -> dict:
    prices = [round(float(value), 2) for value in odds]
    probabilities = None
    if len(prices) >= 2 and all(value > 1 for value in prices):
        probabilities = [round(value, 4) for value in market_probabilities(prices)]
    return {
        "observed_at": observed_at, "market": str(market or ""),
        "label": str(label or ""), "line": _line(label),
        "odds": prices, "probabilities": probabilities,
    }


def _entry_signature(entry: dict) -> tuple:
    return (entry.get("market"), entry.get("label"), entry.get("line"),
            tuple(entry.get("odds") or []))


def merge_market_history(current: dict, previous: dict | None = None,
                         picks: dict | None = None) -> dict:
    """현재 발매 변경만 보존한다. 매 폴링 중복은 넣지 않고 마켓별 최근 50건을 둔다."""
    # Preserve input isolation without allocating an intermediate JSON string.
    history = deepcopy((previous or {}).get("history") or {})
    pick_rows: dict[tuple[str, str], list[dict]] = {}
    for game in (picks or {}).get("live") or []:
        round_no = str(game.get("round") or "")
        for option in game.get("options") or []:
            number = str(option.get("게임번호") or "")
            if number:
                pick_rows.setdefault((round_no, number), []).append(option)

    for round_no, markets in (current.get("markets") or {}).items():
        round_history = history.setdefault(str(round_no), {})
        for game_no, row in (markets or {}).items():
            entries = round_history.setdefault(str(game_no), [])
            if not entries:
                baseline = pick_rows.get((str(round_no), str(game_no))) or []
                if baseline:
                    seed = _history_entry(
                        str((picks or {}).get("generated_at") or current.get("generated_at") or ""),
                        baseline[0].get("market"), baseline[0].get("label"),
                        [option.get("배당") for option in baseline],
                    )
                    entries.append(seed)
            latest = _history_entry(
                str(current.get("generated_at") or ""), row.get("market"),
                row.get("label"), row.get("odds") or [],
            )
            if not entries or _entry_signature(entries[-1]) != _entry_signature(latest):
                entries.append(latest)
            round_history[str(game_no)] = entries[-50:]
    current["history"] = history
    return current


def _carry_forward_prices(current: dict, previous: dict | None) -> dict:
    """이번 폴링이 비었을 때 직전 배당·마켓·회차를 유지한다.

    ``current`` 의 새 생성시각과 병합된 변경 이력(history)은 그대로 두고,
    비어 있는 ``odds``·``markets``·``rounds``·``n`` 만 직전 문서에서 되살린다.
    프론트가 배당 오버레이를 잃지 않고, 하위 갱신도 마지막 가격으로 계속 돈다.
    """
    if not previous:
        return current
    if not current.get("odds") and previous.get("odds"):
        current["odds"] = previous["odds"]
    if not current.get("markets") and previous.get("markets"):
        current["markets"] = previous["markets"]
    if not current.get("rounds") and previous.get("rounds"):
        current["rounds"] = previous["rounds"]
        current["seasons"] = previous.get("seasons") or {}
    if not current.get("n"):
        current["n"] = sum(len(bucket) for bucket in
                           (current.get("odds") or {}).values())
    return current


def main(argv: list[str]) -> int:
    collect_only = "--collect-only" in argv
    loop = 0
    if "--loop" in argv:
        loop = int(argv[argv.index("--loop") + 1])

    while True:
        exit_code = 0
        try:
            database = RuntimeDatabase() if database_enabled() else None
            previous_picks = (database.odds_collection_context()
                              if database is not None else load_artifact("picks_v2", PICKS))
            previous_odds = load_artifact("live_odds", OUT)
            options = {}
            if database is not None and "--kleague-price-windows" in argv:
                from kleague_price_windows import PriceWindowRecorder
                options["price_windows"] = PriceWindowRecorder(database)
            data = merge_market_history(
                collect(previous_picks, previous_odds, **options), previous_odds,
                previous_picks,
            )
            # refresh_once reads the latest DB revision again. Release the collection
            # snapshot first rather than retaining two full picks documents at once.
            # Do not pass it to refresh_once: another publisher may have updated it.
            del previous_picks
            if not data.get("rounds") or not data.get("n"):
                # ⚠️ 한 번의 빈 응답(원천 일시 장애·회차 사이 공백)을 영구 정지로
                #    만들지 않는다. 직전 배당을 유지한 채 생성시각만 새로 찍고,
                #    하위 갱신(refresh_once)도 계속 돌려 picks_v2·추천이 함께
                #    얼어붙지 않게 한다. 2026-09-03 실측: raise 로 바꾼 뒤
                #    live_odds 가 02:02 UTC 에 멈췄고 추천·예측이 같이 멈췄다.
                data = _carry_forward_prices(data, previous_odds)
                del previous_odds
                persist_artifact("live_odds", data, OUT, indent=None)
                if not collect_only and refresh_once(data) != 0:
                    raise RuntimeError("live odds saved but picks_v2 revision refresh failed")
                print("실시간 배당: 이번 폴링에서 발매 회차를 찾지 못해 직전 값을 유지 "
                      f"(회차 {data.get('rounds')}) → runtime artifact live_odds",
                      flush=True)
            else:
                del previous_odds
                persist_artifact("live_odds", data, OUT, indent=None)
                # Standalone mode keeps the immediate refresh contract. The
                # supervisor uses --collect-only and a fresh child under the same
                # odds lock, so the scraper heap is gone before refreshing picks.
                if not collect_only and refresh_once(data) != 0:
                    raise RuntimeError("live odds saved but picks_v2 revision refresh failed")
                print(f"실시간 배당 {data['n']}건 · 회차 {data['rounds']} "
                      "→ runtime artifact live_odds", flush=True)
            # The site polls the database API. File exports are explicit only.
        except Exception as e:                          # noqa: BLE001
            # 여기서 죽으면 화면이 낡은 값을 쓸 뿐이다. 다음 주기에 다시 한다.
            print(f"실시간 배당 실패: {type(e).__name__}: {e}", flush=True)
            exit_code = 1
        if not loop:
            return exit_code
        time.sleep(loop)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
