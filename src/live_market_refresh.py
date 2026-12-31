"""현재 발매 행만으로 picks_v2의 빈·낡은 시장 선택지를 경량 갱신한다.

전체 generate_v2는 과거 데이터와 선수 자료를 함께 읽어 운영 머신의 다른 수집기와
겹치면 OOM으로 종료될 수 있다. 이 경로는 live_odds의 발매 메타데이터와 DB의
확정 경기 기록으로 시장 판정·최근 폼을 갱신한다. 구조 모델/LLM 값은 새로 만들지 않는다.
"""
from __future__ import annotations

import json
import gc
import hashlib
import re
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ai_decision import build_decision_snapshot, event_id, selection_id, offer_id  # noqa: E402
from bets import SEL_NAMES, conflicting_set_handicap, winner_index  # noqa: E402
from devig import market_probabilities  # noqa: E402
from game_dedup import deduplicate_game_sections  # noqa: E402
from prediction_ledger import (LedgerConflictError, LedgerCorruptionError,  # noqa: E402
                               LedgerLockTimeout, PredictionLedgerError)
from prediction_performance import performance_index
from game_pick import VERSION as GAME_PICK_VERSION, choose as choose_game_pick
from prediction_runtime import PredictionRuntime, kickoff_utc  # noqa: E402
from runtime_db import database_enabled, load_artifact, persist_artifact  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PICKS = ROOT / "docs" / "data" / "picks_v2.json"
LIVE_ODDS = ROOT / "docs" / "data" / "live_odds.json"
PREDICTION_LEDGER = ROOT / "data" / "raw" / "prediction_ledger" / "pregame.jsonl"
UNPLAYED = {"경기전", "", "-"}
LINE = re.compile(r"[-+]?\d+(?:\.\d+)?")
GAME_TIME = re.compile(r"(\d{1,2})\.(\d{1,2}).*?(\d{1,2}):(\d{2})")
KST = ZoneInfo("Asia/Seoul")
# Finished fixtures stay on the live board only this long after kickoff. Only
# generate_v2 moves games to `past`; when it stopped completing (2026-08 → 11),
# this incremental refresh kept appending and `live` grew to 3,396 games
# (47.5 MB). Every refresh then decoded and re-encoded the whole document and
# was OOM-killed at ~826 MB on a 1 GB machine. The immutable ledger keeps
# every prediction and settlement; this only bounds the display document.
LIVE_RETENTION_DAYS = 7
# 원장 검증은 매번 전체 해시를 확인해 CPU를 20초쯤 쓴다. 1~2분마다 돌면 이것만으로
# shared-cpu-2x 할당량(0.125코어)을 넘어 서버 전체가 느려진다(2026-12-31 실측).
# 직전 실행이 "변경 없음"이었고 입력도 같으면 이 시간 동안 원장을 다시 열지 않는다.
UNCHANGED_SKIP_SECONDS = 600
UNCHANGED_MARK = Path(tempfile.gettempdir()) / "proodd_market_unchanged"


def _key(round_no, date, home, away) -> tuple[str, str, str, str]:
    return str(round_no), str(date or ""), str(home or ""), str(away or "")


def _aware_timestamp(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _season(live_odds: dict, round_no: object, observed: datetime) -> int:
    """회차가 속한 연도. 새해 1회차는 12월에, 전년도 마지막 회차는 1월에도 관측된다."""
    value = (live_odds.get("seasons") or {}).get(str(round_no))
    return int(value or observed.astimezone(KST).year)


def _game_kickoff(game: dict, observed_at: datetime | None = None) -> datetime | None:
    """Parse the public Proto date as a naive KST kickoff for the ledger."""

    match = GAME_TIME.search(str(game.get("date") or ""))
    if not match:
        return None
    month, day, hour, minute = map(int, match.groups())
    fallback_year = (
        observed_at.astimezone(KST).year
        if observed_at is not None else datetime.now(KST).year
    )
    year = int(game.get("year") or fallback_year)
    if int(game.get("round") or 0) == 1 and month == 12:
        year -= 1
    try:
        return datetime(year, month, day, hour, minute)
    except ValueError:
        return None


def record_live_market_revisions(
    document: dict,
    observed_at: str,
    runtime: PredictionRuntime,
) -> dict[str, int]:
    """Persist every newly published pregame market decision before serving it.

    ``refresh_document`` remains a fileless document transform with DB disabled;
    in DB mode it reads confirmed history before building new decision snapshots.
    A conflicting game's unrecorded decision is withheld, never published as a
    valid prediction. Corruption, lock and timestamp failures still fail closed.
    """

    observed = _aware_timestamp(observed_at)
    if observed is None:
        raise PredictionLedgerError("live market observed_at must include a timezone")
    counts = {"predictions": 0, "skipped": 0, "withheld": 0}
    candidates: list[tuple[dict, dict, str]] = []
    latest_by_event = dict(runtime._cached_latest())

    # Validate the complete publish set before the first append. Expected stale
    # or malformed post-kickoff rows are withheld per game; a timestamp rollback
    # aborts the batch so old prices can never replace a newer published revision.
    for game in document.get("live") or []:
        snapshot = game.get("decision_snapshot") or {}
        if (game.get("prediction_status") == "withheld_unrecorded_live_revision"
                and game.get("live_revision_withheld_at") == observed_at):
            counts["withheld"] += 1
            continue
        if (
            game.get("status") != "경기전"
            or game.get("live_market_observed_at", snapshot.get("as_of")) != observed_at
        ):
            continue
        kickoff = _game_kickoff(game, observed)
        freeze_at = (_aware_timestamp(kickoff_utc(kickoff)) - timedelta(minutes=30)
                     if kickoff is not None else None)
        revision_time = _aware_timestamp(snapshot.get("as_of"))
        if freeze_at is None or revision_time is None or revision_time >= freeze_at:
            game["추천"] = None
            game.pop("decision_snapshot", None)
            game.pop("prediction_record", None)
            game["prediction_status"] = "withheld_unrecorded_live_revision"
            game["_liveOddsChanged"] = True
            counts["withheld"] += 1
            continue
        event = str(snapshot.get("event_id") or "")
        existing = latest_by_event.get(event)
        if existing is not None and (
            _aware_timestamp(existing.get("as_of")) > revision_time
            or _aware_timestamp(existing.get("market_observed_at") or existing.get("as_of")) > observed
        ):
            raise PredictionLedgerError(
                "live market timestamp regressed behind the prediction ledger"
            )
        candidates.append((game, snapshot, kickoff_utc(kickoff)))

    touched: list[tuple[dict, dict]] = []
    entries = [
        {
            "game": game,
            "kickoff": kickoff_at,
            "market_observed_at": observed_at,
        }
        for game, _snapshot, kickoff_at in candidates
    ]
    try:
        batch_results = runtime.record_pregame_batch(entries)
    except LedgerConflictError:
        # The batch is atomic: no predictions were committed on conflict.
        # Isolate only conflicting games, like the full generator, while
        # retaining chain verification and strict immutable append checks.
        # Reuse one verified chain rather than re-reading it for every game.
        batch_results = []
        with runtime.ledger.verified_session():
            for entry in entries:
                try:
                    batch_results.append(runtime.record_pregame(**entry))
                except LedgerConflictError as exc:
                    batch_results.append(exc)
    for (game, snapshot, _kickoff_at), result in zip(candidates, batch_results):
        if isinstance(result, LedgerConflictError):
            game["추천"] = None
            game.pop("decision_snapshot", None)
            game.pop("prediction_record", None)
            game["prediction_revision_id"] = None
            game["prediction_status"] = "withheld_unrecorded_live_revision"
            game["prediction_ledger_reason"] = "ledger_conflict"
            game["live_revision_withheld_at"] = observed_at
            game["_liveOddsChanged"] = True
            counts["withheld"] += 1
            counts["conflicts"] = counts.get("conflicts", 0) + 1
            print(f"경량 시장 판정 원장 충돌 격리: {snapshot.get('decision_id')}: {result}", flush=True)
            continue
        counts["predictions" if result is not None and result.appended else "skipped"] += 1
        record = result.record if result is not None else latest_by_event.get(
            str(snapshot.get("event_id") or "")
        )
        if (
            record is None
            or record.get("input_revision_hash") != snapshot.get("input_revision_hash")
        ):
            raise PredictionLedgerError("exact live market revision missing after ledger append")
        latest_by_event[str(snapshot.get("event_id") or "")] = record
        touched.append((game, record))

    latest_ui = runtime.ui_records()
    document["prediction_performance"] = performance_index(latest_ui)
    market_records = runtime.market_records()
    from multi_market_recommendations import performance as market_performance
    document['market_recommendation_performance'] = market_performance(market_records)
    for game in [*(document.get('live') or []), *(document.get('past') or [])]:
        record = market_records.get(game.get('event_id') or event_id(game))
        if record is not None:
            game['market_prediction_record'] = record
        current = game.get('market_recommendations') or {}
        snapshot = game.get('decision_snapshot') or {}
        if current.get('items') and (record is None or (snapshot.get('decision_id')
                and record['prediction_snapshot_id'] != snapshot['decision_id'])):
            game['market_recommendations'] = {'version': 'multi-market-recommendations-v1',
                'status': 'unrecorded_revision', 'items': [], 'validated_edge': False}
    for game, record in touched:
        snapshot = game.get("decision_snapshot") or {}
        game["prediction_revision_id"] = record.get("snapshot_id")
        if snapshot.get("action") == "withhold":
            game.pop("prediction_record", None)
            game["prediction_status"] = "recorded_withhold"
            continue
        ui_record = latest_ui.get(snapshot.get("event_id"))
        if (
            ui_record is None
            or ui_record.get("prediction_snapshot_id") != record.get("snapshot_id")
        ):
            raise PredictionLedgerError("published live decision does not match exact ledger revision")
        game["prediction_record"] = ui_record
        game["prediction_status"] = "recorded_pregame"
    return counts


def _options(rows: list[dict]) -> list[dict]:
    options = []
    for row in sorted(rows, key=lambda value: int(value.get("game_no") or 0)):
        if conflicting_set_handicap(row):
            continue
        odds = [float(value) for value in row.get("odds") or []]
        family = row.get("market")
        names = SEL_NAMES.get((family, len(odds)))
        if not names or len(names) != len(odds) or any(value <= 1 for value in odds):
            continue
        probabilities = market_probabilities(odds)
        match = LINE.search(str(row.get("label") or ""))
        line = float(match.group()) if match and family in {
            "언더오버", "핸디캡", "전반언더오버", "전반핸디캡",
        } else None
        for index, (name, price, probability) in enumerate(zip(names, odds, probabilities)):
            options.append({
                "market": family, "n_way": len(odds),
                "label": row.get("label") or "", "line": line,
                "선택": name, "배당": round(price, 2),
                "시장확률": round(probability, 4), "모델확률": None,
                "최종확률": round(probability, 4), "확률근거": "shin_market_live",
                "AI반영": False, "AI잔차": None,
                "게임번호": str(row.get("game_no")), "적중": None,
            })
    return options


def _pick_drift(record: dict | None, options: list[dict],
                observed_at: str) -> dict | None:
    """고정된 사전 픽이 지금 시장 기준으로는 더 이상 유리한 쪽이 아닌지 본다.

    같은 마켓(같은 기준선)의 선택지 중 시장확률이 가장 높은 쪽이 고정 픽과
    다르면 드리프트로 본다. 이미 배팅한 사용자에게 "조건이 바뀌었다"만 알린다.
    """
    if not isinstance(record, dict) or not record.get("selection"):
        return None
    market = record.get("market")
    label = record.get("label") or ""
    pinned_selection = record.get("selection")
    same_market = [
        o for o in options
        if o.get("market") == market and (o.get("label") or "") == label
    ]
    if len(same_market) < 2 or not any(
        o.get("선택") == pinned_selection for o in same_market
    ):
        return None
    favored = max(same_market, key=lambda o: o.get("시장확률") or 0.0)
    if favored.get("선택") == pinned_selection:
        return None
    return {
        "pinned_selection": pinned_selection,
        "pinned_market": market,
        "pinned_label": label,
        "pinned_odds": record.get("odds"),
        "market_selection": favored.get("선택"),
        "market_odds": favored.get("배당"),
        "market_probability": round(favored.get("시장확률") or 0.0, 4),
        "observed_at": observed_at,
    }


def _option_signature(option: dict) -> tuple:
    """가격뿐 아니라 시장 종류와 기준점 변경도 하나의 revision으로 본다."""
    return (
        str(option.get("게임번호") or ""), str(option.get("market") or ""),
        str(option.get("label") or ""), option.get("line"),
        str(option.get("선택") or ""), option.get("배당"),
    )


def refresh_document(document: dict, live_odds: dict, *,
                     now: datetime | None = None, player_document: dict | None = None) -> tuple[dict, int]:
    observed_at = str(live_odds.get("generated_at") or "")
    if not observed_at or not isinstance(live_odds.get("markets"), dict):
        return document, 0
    observed = _aware_timestamp(observed_at)
    use_database = database_enabled()
    # DB-off callers retain deterministic, fileless replay at the feed's clock.
    # Operational DB refreshes additionally reject feeds stale across kickoff.
    clock = now or (datetime.now(timezone.utc) if use_database else observed)
    if clock is not None and clock.tzinfo is None:
        clock = clock.replace(tzinfo=KST)
    decision_clock = max(observed, clock) if observed and clock else None
    from fixed_tipster_hybrid import load_votes, context as tipster_context
    # DB-off is an unavailable electorate, not a verified zero-vote result.
    # Keep a non-empty error sentinel so neither downstream `or []` erases it.
    tipster_votes = None if use_database else [{"_tipster_load_error": True}]
    form_provider = None
    fixture_document = player_document
    fixtures_loaded = player_document is not None
    kbo_model_document = None
    kbo_model_document_loaded = False
    mlb_model_document = None
    mlb_model_document_loaded = False
    # Tiny independent KBO feed: do not wait for the all-sports player job.
    from kbo_pregame import current_document, display_info
    kbo_document = current_document() if use_database else {"games": []}
    if player_document is not None:
        kbo_document = player_document
    existing = {
        _key(game.get("round"), game.get("date"), game.get("home"), game.get("away")): game
        for game in document.get("live") or []
    }
    archived = {_key(game.get("round"), game.get("date"), game.get("home"), game.get("away"))
                for game in document.get("past") or []}
    grouped: dict[tuple, list[dict]] = {}
    for round_no, markets in live_odds["markets"].items():
        for row in (markets or {}).values():
            key = _key(round_no, row.get("date"), row.get("home"), row.get("away"))
            if key not in existing and key in archived:
                continue  # Never resurrect an archived game or replace its frozen record.
            # An outage can miss an entire day's non-football fixtures. Recover
            # recent identities even after they finish, but never invent a
            # pregame prediction from their final prices (can_predict below).
            # Keep historical rounds out: only today/yesterday in the real KST clock.
            if row.get("result") not in UNPLAYED and key not in existing:
                kickoff = _game_kickoff({**row, "round": round_no}, observed)
                if kickoff is None or decision_clock is None:
                    continue
                age_days = (decision_clock.astimezone(KST).date() - kickoff.date()).days
                if age_days not in (0, 1):
                    continue
            grouped.setdefault(key, []).append(row)

    def available_fixture_document():
        nonlocal fixtures_loaded, fixture_document
        if use_database and not fixtures_loaded:
            fixtures_loaded = True
            try:
                from runtime_db import RuntimeDatabase
                fixtures = []
                for fixture_key, values in grouped.items():
                    sample = existing.get(fixture_key) or {
                        **values[0], 'round': fixture_key[0],
                        'year': _season(live_odds, fixture_key[0], observed),
                    }
                    start = _game_kickoff(sample, observed)
                    if (start is not None and decision_clock < start.replace(tzinfo=KST)
                            and all(row.get('result') in UNPLAYED for row in values)):
                        fixtures.append((sample.get('league'),sample.get('home'),sample.get('away'),kickoff_utc(start)))
                fixture_document = RuntimeDatabase().player_fixtures_document(fixtures)
            except (OSError, ValueError, sqlite3.Error):
                fixture_document = None
        return fixture_document

    changed = 0
    for key, rows in grouped.items():
        options = _options(rows)
        if not options:
            continue
        game = existing.get(key)
        if game is None:
            sample = rows[0]
            game = {
                "year": _season(live_odds, key[0], _aware_timestamp(observed_at)
                                or datetime.now(timezone.utc)), "round": int(key[0]),
                "date": sample.get("date"), "league": sample.get("league"),
                "sport": sample.get("sport"), "home": sample.get("home"),
                "away": sample.get("away"), "no_model": True,
            }
            document.setdefault("live", []).append(game)
            existing[key] = game
        pregame = all(row.get("result") in UNPLAYED for row in rows)
        kickoff = _game_kickoff(game, observed)
        can_predict = bool(pregame and kickoff is not None and decision_clock is not None
                           and decision_clock < kickoff.replace(tzinfo=KST))
        old_options = game.get("options") or []
        # Official full-game results can restore display state, never a missing
        # pregame prediction. Half/handicap/total settlement is not game completion.
        result_labels = {"승패": {"홈승", "홈패"},
                         "승무패": {"홈승", "무승부", "홈패"},
                         "승①패": {"홈승", "①", "홈패"},
                         "승⑤패": {"홈승", "⑤", "홈패"}}
        recovered_result = bool(
            not can_predict and kickoff and decision_clock
            and decision_clock >= kickoff.replace(tzinfo=KST)
            and (game.get("odds_recovered_after_start") or not old_options)
            and any(row.get("result") in result_labels.get(row.get("market"), set())
                    for row in rows))
        result_changed = recovered_result and game.get("official_event_status") != "RESULT"
        if result_changed:
            game["official_event_status"] = "RESULT"
            game["official_event_status_source"] = "current_proto_full_game_result"
        # A recorded decision and its option vector are one revision. After
        # T-30 preserve both; before T-30 publish a new, ledger-backed revision.
        frozen = bool(kickoff and decision_clock and
                      decision_clock >= kickoff.replace(tzinfo=KST) - timedelta(minutes=30))
        if frozen and old_options:
            changed += int(result_changed)
            continue
        # Kickoff 뒤에는 저장된 사전 가격·선택을 절대 덮어쓰지 않는다. 예전 코드는
        # 종료/진행 행의 배당으로 options를 교체한 뒤 원장을 제거해 라이브 화면이
        # 영원히 "재계산 대기"가 됐다. 기존 가격이 전혀 없을 때만 복구용으로 받는다.
        if not can_predict and old_options:
            changed += int(result_changed)
            continue
        player_changed = False
        player_capture = None
        new_kbo_daily_state = None
        if can_predict and game.get("league") == "KBO":
            from pregame_player_capture import capture
            player_capture = capture(game, kbo_document,
                observed_at=decision_clock.isoformat(), kickoff=kickoff_utc(kickoff))
            if player_capture.get("status") == "captured":
                records = [r for r in kbo_document.get("games", [])
                           if r.get("game_id") == player_capture.get("source_game_id")]
                if len(records) == 1:
                    info = display_info(records[0])
                    player_changed = game.get("선발") != info
                    game["선발"] = info
            if use_database and not kbo_model_document_loaded:
                kbo_model_document_loaded=True
                from runtime_db import load_document
                kbo_model_document=load_document('kbo_model_candidate_state',ROOT/'data/raw/kbo_model_candidate_state.json') or {}
            if kbo_model_document:
                target_day=kickoff.date().isoformat()
                state=(kbo_model_document.get('daily_states') or {}).get(target_day)
                if isinstance(state,dict) and state.get('status')=='available':
                    new_kbo_daily_state=state
                    old_state=game.get('research_kbo_daily_state') or {}
                    player_changed=player_changed or state.get('daily_state_hash')!=old_state.get('daily_state_hash')
        elif can_predict and game.get('league')=='MLB' and (use_database or player_document is not None):
            from pregame_player_capture import capture
            player_capture = capture(game,available_fixture_document(),
                observed_at=decision_clock.isoformat(),kickoff=kickoff_utc(kickoff))
            if use_database and not mlb_model_document_loaded:
                mlb_model_document_loaded=True
                from runtime_db import load_document
                mlb_model_document=load_document('mlb_model_candidate_inputs',ROOT/'data/raw/mlb_model_candidate_inputs.json') or {}
            if mlb_model_document:
                lightweight=capture(game,mlb_model_document,observed_at=decision_clock.isoformat(),kickoff=kickoff_utc(kickoff))
                new_input=lightweight.get('candidate_input') or {}
                prior_input=player_capture.get('candidate_input') or {}
                new_at=_aware_timestamp(new_input.get('observed_at'))
                prior_at=_aware_timestamp(prior_input.get('observed_at'))
                if (new_input.get('status')=='captured' and
                        new_at is not None and (prior_at is None or new_at>prior_at)):
                    player_capture=lightweight
            candidate_input=player_capture.get('candidate_input') or {}
            prior_input=(game.get('research_player_inputs') or {}).get('candidate_input') or {}
            player_changed=(candidate_input.get('status')=='captured' and
                            candidate_input.get('response_sha256')!=prior_input.get('response_sha256'))
        old_signature = [_option_signature(row) for row in old_options]
        new_signature = [_option_signature(row) for row in options]
        old_lines = {
            (str(row.get("게임번호") or ""), str(row.get("market") or "")):
            (str(row.get("label") or ""), row.get("line"))
            for row in old_options
        }
        new_lines = {
            (str(row.get("게임번호") or ""), str(row.get("market") or "")):
            (str(row.get("label") or ""), row.get("line"))
            for row in options
        }
        line_changed = bool(old_options) and old_lines != new_lines
        target_status = "경기전" if pregame else (
            game.get("status") if game.get("status") not in {None, "", "경기전", "배당대기"}
            else "결과확인"
        )
        form_payload = None
        display_changed = False
        if use_database and can_predict:
            if form_provider is None:
                from team_form import DatabaseTeamForms

                sports = tuple(sorted({row.get("sport") for values in grouped.values()
                                       for row in values if row.get("sport")})) or None
                form_provider = DatabaseTeamForms(observed, clock, sports=sports)
            form_payload = form_provider.for_game(game, kickoff)
            # Display context is excluded from ledger_features and decision input
            # hashes. Never edit a saved revision's canonical form fields here.
            # A later check of identical results is not a changed match. Keep
            # the original cutoff unless an actual display value changed.
            prior_form = game.get("team_form_display") or {}
            display_changed = ({k: v for k, v in prior_form.items() if k != "form_before"}
                               != {k: v for k, v in form_payload.items() if k != "form_before"})
            if display_changed:
                game["team_form_display"] = form_payload
        snapshot = game.get("decision_snapshot") or {}
        selected = [row for row in old_options
                    if row.get("selection_id") == snapshot.get("selection_id")
                    and row.get("offer_id") == snapshot.get("offer_id")]
        broken_revision = (snapshot.get("action") == "market_reference" and
                           (not snapshot.get("selection_id") or len(selected) != 1 or
                            selected[0].get("시장확률") !=
                            (snapshot.get("probability") or {}).get("market")))
        tipster_changed = False
        if can_predict and use_database and game.get("sport") in {"bs", "bk", "sc", "vl"} and tipster_votes is None:
            tipster_votes = load_votes(decision_clock.isoformat())
        if can_predict and game.get("sport") in {"bs", "bk", "sc", "vl"}:
            from market_diversity import build_market_candidates
            market_candidates = build_market_candidates(dict(game, options=options), tipster_votes or [],
                decision_clock.isoformat(), decision_clock.isoformat())
            if game.get("market_candidates") != market_candidates:
                # New same-line evidence is display-only. Publish it even when
                # prices and winner votes are unchanged; do not rewrite the pick.
                game["market_candidates"] = market_candidates
                display_changed = True
            if old_signature == new_signature:
                from multi_market_recommendations import build as build_market_recommendations
                try:
                    market_recommendations = build_market_recommendations(
                        game, tipster_votes or [], decision_clock.isoformat(), decision_clock.isoformat(),
                        market_candidates=market_candidates)
                    prior_market = game.get('market_recommendations') or {}
                    if (market_recommendations.get('evidence_hash'), market_recommendations.get('status')) != (
                            prior_market.get('evidence_hash'), prior_market.get('status')):
                        tipster_changed = True
                except (OSError, ValueError, TypeError, KeyError, ImportError):
                    pass  # Full build reports source failures without dropping winner picks.
            info = tipster_context(game, tipster_votes or [], decision_clock.isoformat(), decision_clock.isoformat())
            prior = snapshot.get("tipster_hybrid") or {}
            tipster_changed = tipster_changed or (info.get("version"), info.get("status"), info.get("reason"), info.get("evidence_hash")) != (prior.get("version"), prior.get("input_status", prior.get("status")), prior.get("input_reason", prior.get("reason")), prior.get("evidence_hash"))
            # Old no-vote snapshots withheld the pick under the same input
            # status/reason. Re-evaluate once before T-30 under the new policy.
            if (info.get("reason") == "no_eligible_pregame_votes"
                    and prior.get("status") == "withheld"
                    and prior.get("reason") == "no_eligible_pregame_votes"):
                tipster_changed = True
        # A fixture recorded before this version of the all-market pick needs one more
        # revision, or its shown pick would never be frozen and graded. Stop well
        # before T-30: a later revision would withdraw the recorded prediction.
        # game_pick_version marks the attempt, so it happens at most once per fixture.
        pick_unrecorded = (can_predict and game.get("prediction_record")
                           and ((game.get("game_pick_record") or {}).get("pick") or {}).get("version") != GAME_PICK_VERSION
                           and game.get("game_pick_version") != GAME_PICK_VERSION
                           and decision_clock < kickoff.replace(tzinfo=KST) - timedelta(minutes=40)
                           and choose_game_pick(game) is not None)
        # A starter ruled out after the record is a reason of its own, tried once per outcome.
        starter_pick_changed = False
        saved_value = ((game.get("game_pick_record") or {}).get("pick") or {}).get("starter_out")
        if (can_predict and (game.get("prediction_record") or game.get("game_pick_record"))
                and (saved_value or (game.get("starter_out") or {}).get("favours"))
                and decision_clock < kickoff.replace(tzinfo=KST) - timedelta(minutes=40)):
            latest_pick = choose_game_pick(game)  # Fresh options have no identifiers yet.
            starter_pick_value = (latest_pick or {}).get("starter_out")
            tried = (game.get("game_pick_news") or {}).get("starter_out", [])
            starter_pick_changed = starter_pick_value != saved_value and starter_pick_value not in tried
        if (old_signature == new_signature and not pick_unrecorded and not starter_pick_changed and game.get("status") == target_status
                and not broken_revision and not player_changed and not tipster_changed):
            changed += int(display_changed)
            continue
        game.update({
            "status": target_status, "no_odds": False, "options": options,
            "선택지수": len(options),
        })
        if line_changed:
            game["market_line_changed"] = True
            game["market_line_changed_at"] = observed_at
            game["market_line_revision"] = {
                "before": [
                    {"game_no": key_[0], "market": key_[1], "label": value[0], "line": value[1]}
                    for key_, value in sorted(old_lines.items())
                ],
                "after": [
                    {"game_no": key_[0], "market": key_[1], "label": value[0], "line": value[1]}
                    for key_, value in sorted(new_lines.items())
                ],
            }
        if can_predict:
            if starter_pick_changed:
                game.setdefault("game_pick_news", {})["starter_out"] = [*tried, starter_pick_value]
            # Only new/unpinned decisions capture context; never rewrite frozen inputs.
            fixture_document = available_fixture_document()
            if new_kbo_daily_state is not None:
                game['research_kbo_daily_state']=new_kbo_daily_state
            if isinstance(player_capture,dict) and player_capture.get('status')=='captured':
                game['research_player_inputs']=player_capture
            elif (use_database or player_document is not None) and not player_changed:
                from pregame_player_capture import capture
                capture_clock = datetime.now(timezone.utc) if use_database and now is None else decision_clock
                game["research_player_inputs"] = capture(
                    game, fixture_document, observed_at=capture_clock.isoformat(),
                    kickoff=kickoff_utc(kickoff))
            if form_payload is not None:
                game.update(form_payload)
            game.update({
                "판단": "실시간 시장 기준", "추천": None,
                "해설": None, "해설기본": None,
                "설명메타": {"kind": "structured_ui", "affects_probability": False},
            })
            # A later lineup is a NEW decision, not evidence backdated into the
            # older odds snapshot. Keep the actual market clock in provenance.
            player_clock = _aware_timestamp((game.get("선발") or {}).get("updated_at"))
            revision_time = max(observed, player_clock) if player_clock else observed
            if starter_pick_changed or (tipster_votes is not None and game.get("sport") in {"bs", "bk", "sc", "vl"}):
                revision_time = max(revision_time, decision_clock)
            # Capturing a source can finish after the refresh started. It is a
            # new decision clock, never evidence backdated to an older snapshot.
            player_input=game.get('research_player_inputs') or {}
            available=_aware_timestamp(player_input.get('observed_at')) if player_input.get('status')=='captured' else None
            if available is not None:
                revision_time=max(revision_time,available)
            state_available=_aware_timestamp((game.get('research_kbo_daily_state') or {}).get('available_at'))
            if state_available is not None:
                revision_time=max(revision_time,state_available)
            revision_stamp = revision_time.isoformat() if revision_time != observed else observed_at
            game["live_market_observed_at"] = observed_at
            game["game_pick_version"] = GAME_PICK_VERSION
            game["decision_snapshot"] = build_decision_snapshot(
                game, as_of=revision_stamp, built_at=max(decision_clock,revision_time).isoformat(),
                tipster_votes=tipster_votes or [],
                market_observed_at=observed_at,
                explanation_kind="structured_ui",
            )
            game.pop("pick_drift", None)
            game.pop("_liveOddsChanged", None)
        else:
            # 경기 후 복구한 가격으로 사전 추천을 소급 생성하지 않는다.
            game.pop("decision_snapshot", None)
            game["추천"] = None
            game["prediction_status"] = (
                "withheld_unrecorded_live_revision" if pregame else "prediction_ledger_required")
            if pregame:
                game["live_revision_withheld_at"] = observed_at
                game["_liveOddsChanged"] = True
            game["odds_recovered_after_start"] = True
        changed += 1

    expired = _drop_expired_live_games(document, decision_clock)
    changed += expired
    removed = deduplicate_game_sections(document)
    changed += removed
    if changed:
        document["generated_at"] = observed_at
        document["rounds"] = sorted({
            int(game.get("round")) for game in document.get("live") or []
            if str(game.get("round") or "").isdigit()
        })
        document["live_market_refresh"] = {
            "generated_at": observed_at, "games_changed": changed,
            "source": "current_proto_market_rows",
            "duplicate_reissues_removed": removed,
            "expired_live_removed": expired,
        }
    return document, changed


def _drop_expired_live_games(document: dict, clock: datetime | None) -> int:
    """Remove live-board games whose kickoff is older than the retention window.

    Games without a parseable kickoff are kept. Nothing is written to the ledger.
    """
    if clock is None:
        return 0
    cutoff = clock.astimezone(KST).replace(tzinfo=None) - timedelta(days=LIVE_RETENTION_DAYS)
    live = document.get("live") or []
    kept = []
    for game in live:
        kickoff = _game_kickoff(game, clock)
        if kickoff is None or kickoff >= cutoff:
            kept.append(game)
    if len(kept) != len(live):
        document["live"] = kept
    return len(live) - len(kept)


def settle_live_market_results(live_odds: dict, runtime: PredictionRuntime) -> int:
    """Compose partial results from fresh state while owning the ledger lock."""
    with runtime.settlement_session():
        return _settle_live_market_results_locked(live_odds, runtime)


def _settle_live_market_results_locked(live_odds: dict, runtime: PredictionRuntime) -> int:
    """Append exact-offer official outcomes without editing frozen predictions.

    Works even when a finished game has left picks_v2. No fuzzy matching, new
    predictions or price replacement; ambiguous duplicate result rows are skipped.
    """
    observed = _aware_timestamp(live_odds.get("generated_at"))
    if observed is None:
        raise PredictionLedgerError("settlement feed timestamp must include a timezone")
    candidates = {}
    for round_no, markets in (live_odds.get("markets") or {}).items():
        for row in markets.values():
            if row.get("result") in UNPLAYED or conflicting_set_handicap(row):
                continue
            game = {**row, "round": int(round_no), "year": _season(live_odds, round_no, observed)}
            kickoff = _game_kickoff(game, observed)
            if kickoff is None or kickoff.replace(tzinfo=KST) > observed:
                continue
            # Prevent a stale yearless feed from matching another year's fixture.
            if observed - kickoff.replace(tzinfo=KST) > timedelta(days=90):
                continue
            names = SEL_NAMES.get((row.get("market"), row.get("n_way")))
            if not names or len(names) != row.get("n_way"):
                continue
            void = row.get("result") in {"취소", "연기", "중단", "무효"}
            void = void or (row.get('market')=='승패' and row.get('n_way')==2 and row.get('result')=='무승부')
            winner = winner_index(row.get("n_way"), row.get("result"))
            if (row.get("sport") == "vl" and row.get("market") == "핸디캡"
                    and not void and row.get("result") not in {"핸디승", "핸디패", "핸디무"}):
                continue
            if not void and winner is None:
                continue
            line = None
            if row.get("market") in {"핸디캡", "언더오버", "전반핸디캡", "전반언더오버"}:
                match = LINE.search(str(row.get("label") or ""))
                if match is None:
                    continue
                line = float(match.group())
            for index, name in enumerate(names):
                option = {"market": row.get("market"), "label": row.get("label") or "",
                          "line": line, "선택": name, "게임번호": str(row.get("game_no"))}
                key = (event_id(game), selection_id(game, option), offer_id(game, option))
                candidates.setdefault(key, []).append((
                    "void" if void else "hit" if index == winner else "miss", row, round_no))
    # A changed line can lose the original product's displayed final grade.
    # Recover only sealed full-game terms with an independently confirmed score.
    from frozen_market_results import add_frozen_candidates, settlement_source
    add_frozen_candidates(candidates, live_odds, runtime._cached_latest(), observed)
    # All outcomes below require an exact saved product. Keep
    # full-chain verification, but do not expand historical display records for
    # fixtures that cannot possibly settle during this cycle.
    events = {event for event, _selection, _offer in candidates}
    pending = []
    for event, record in runtime.ui_records(events=events).items():
        key = (event, record.get("selection_id"), record.get("offer_id"))
        matches = candidates.get(key, [])
        if len(matches) != 1:
            continue
        result, row, round_no = matches[0]
        if record.get("result") == result:
            continue  # Full generator may already have settled with extra score metadata.
        outcome = {"result": result, "selection_id": record["selection_id"]}
        if row.get('_frozen_score_source'):
            outcome['settlement_basis'] = 'frozen_line_final_score'
        else:
            outcome['official_result'] = row.get('result')
        pending.append(dict(
            event_id=event, expected_snapshot_id=record.get('prediction_snapshot_id'),
            outcome=outcome,
            settled_at=observed.isoformat(),
            source=settlement_source(row, round_no)))
    # Research arms also exist when the operating policy abstains. Settle their
    # exact saved offers without inventing an operating bet or touching wallets.
    from decimal import Decimal,ROUND_HALF_UP
    import math
    indexed={entry['event_id']:entry for entry in pending}
    from multi_market_recommendations import result_for_offer
    for event, record in runtime.market_records(events=events).items():
        grades = dict(record.get('market_recommendation_results') or {})
        source = None
        for item in record['market_recommendations']['items']:
            matches = candidates.get((event, item.get('selection_id'), item.get('offer_id')), [])
            if len(matches) != 1:
                continue
            status, row, round_no = matches[0]
            grade = result_for_offer(item, status)
            source = settlement_source(row, round_no)
            grade['source'] = source
            comparisons = {}
            for name, arm in (item.get('comparisons') or {}).items():
                comparison_rows = candidates.get((event, arm.get('selection_id'), arm.get('offer_id')), [])
                if len(comparison_rows) == 1:
                    comparison = dict(item, **{k: arm[k] for k in ('selection_id','offer_id','odds','model')})
                    comparisons[name] = result_for_offer(comparison, comparison_rows[0][0])
                    comparisons[name]['source'] = source
            grade['comparisons'] = comparisons
            grades[item['offer_id']] = grade
        if source is None or grades == record.get('market_recommendation_results'):
            continue
        prior_time = _aware_timestamp(record.get('settled_at'))
        if prior_time is not None and observed <= prior_time:
            continue  # No backward or same-clock conflicting official correction.
        if event not in indexed:
            operating = runtime._cached_latest()[event].get('predictions') or {}
            matches = candidates.get((event, operating.get('selection_id'), operating.get('offer_id')), [])
            entry = dict(event_id=event, expected_snapshot_id=record['prediction_snapshot_id'],
                        outcome={'result': matches[0][0] if len(matches)==1 else 'not_selected' if operating.get('action')=='withhold' else 'pending',
                        'selection_id': operating.get('selection_id')}, settled_at=observed.isoformat(), source=source)
            indexed[event] = entry; pending.append(entry)
        indexed[event]['outcome']['market_recommendation_results'] = grades
    for field, records in (("featured_pick_result", runtime.featured_records(events=events)),
                           ("game_pick_result", runtime.game_pick_records(events=events))):
        for event, record in records.items():
            pick = record["pick"]
            matches = candidates.get((event, pick["selection_id"], pick["offer_id"]), [])
            if len(matches) != 1:
                continue
            status, row, round_no = matches[0]
            prior = record["result"] or {}
            prior_time = _aware_timestamp(record["settled_at"])
            if prior.get("result") == status or (prior and prior_time is not None and observed <= prior_time):
                continue
            source = settlement_source(row, round_no)
            grade = result_for_offer(dict(pick, model=pick["version"]), status)
            grade['source'] = source
            if row.get('_frozen_score_source'):
                grade['settlement_basis'] = 'frozen_line_final_score'
            else:
                grade['official_result'] = row['result']
            if event not in indexed:
                operating = runtime._cached_latest()[event]["predictions"]
                entry = dict(event_id=event, expected_snapshot_id=record["prediction_snapshot_id"],
                             outcome={"result": "not_selected" if operating.get("action") == "withhold" else "pending",
                                      "selection_id": operating.get("selection_id")},
                             settled_at=observed.isoformat(), source=source)
                indexed[event] = entry
                pending.append(entry)
            indexed[event]["outcome"][field] = grade
    for event,record in runtime.candidate_records(events=events).items():
        outcomes={};official=None;source=None
        for name,arm in record['arms'].items():
            matches=candidates.get((event,arm.get('selection_id'),arm.get('offer_id')),[])
            if len(matches)!=1:
                continue
            status,row,round_no=matches[0]
            odds=arm.get('odds')
            if not isinstance(odds,(int,float)) or not math.isfinite(odds) or not odds>1:
                continue
            profit=(int((Decimal(str(odds))*10000).quantize(Decimal(1),rounding=ROUND_HALF_UP))-10000
                    if status=='hit' else -10000 if status=='miss' else 0)
            outcomes[name]=dict(result=status,selection_id=arm['selection_id'],offer_id=arm['offer_id'],
                                model_artifact_hash=arm.get('model_artifact_hash'),
                                hypothetical_stake_won=10000,hypothetical_net_won=profit,
                                paper_wallet_affected=False,monthly_cap_applied=False)
            official=row.get('result')
            source=settlement_source(row, round_no)
        if not outcomes:
            continue
        if event not in indexed:
            # If operating selected, retain its official grade too. Unsupported
            # markets/ambiguous matches remain pending rather than guessed.
            pred=record['predictions'];grade='not_selected' if pred.get('action')=='withhold' else 'pending'
            matches=candidates.get((event,pred.get('selection_id'),pred.get('offer_id')),[])
            if len(matches)==1:grade=matches[0][0]
            entry=dict(event_id=event,outcome={'result':grade,'selection_id':pred.get('selection_id'),
                                             'official_result':official},settled_at=observed.isoformat(),source=source)
            indexed[event]=entry;pending.append(entry)
        indexed[event]['outcome']['research_candidate_results']=outcomes
    return sum(result.appended for result in runtime.settle_latest_batch(pending))


def _unchanged_key(document: dict, live_odds: dict) -> str:
    """원장 단계의 결과를 바꿀 수 있는 입력. 진행 중인 경기의 시계("90'")는 뺀다."""
    settled = [
        (round_no, number, row.get("market"), row.get("label"), row.get("n_way"), row.get("result"))
        for round_no, markets in sorted((live_odds.get("markets") or {}).items())
        for number, row in sorted(markets.items())
        if row.get("result") in {"취소", "연기", "중단", "무효"}
        or winner_index(row.get("n_way"), row.get("result")) is not None
    ]
    events = []
    if database_enabled():
        from runtime_db import RuntimeDatabase
        database = RuntimeDatabase()
        for stream in ("absence_news_v1", "futurepick_public_pick_v1"):
            row = database.latest_event(stream) or {}
            events.append((row.get("pick_id"), row.get("observed_at"), row.get("event_type")))
        try:
            events.append(database.settlement_input_revisions())
        except sqlite3.Error:
            events.append(time.time())      # 확인하지 못하면 생략하지 않고 다시 판정한다
    body = json.dumps([document.get("generated_at"), settled, events], ensure_ascii=False, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _recently_unchanged(key: str) -> bool:
    try:
        return (0 <= time.time() - UNCHANGED_MARK.stat().st_mtime < UNCHANGED_SKIP_SECONDS
                and UNCHANGED_MARK.read_text(encoding="utf-8") == key)
    except OSError:
        return False


def refresh_once(live_odds: dict | None = None, *, skip_unchanged: bool = False) -> int:
    started = time.monotonic()
    cpu_started = time.process_time()

    def stage(name: str) -> None:
        memory = ""
        # Linux ru_maxrss is KiB; do not mislabel macOS bytes or process peak as
        # total machine memory. This is diagnostic only, never an admission gate.
        if sys.platform.startswith("linux"):
            import resource
            memory = f" peak_rss_kib={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}"
        print(f"경량 시장 판정 단계={name} 경과={time.monotonic() - started:.1f}s "
              f"cpu={time.process_time() - cpu_started:.1f}s{memory}", flush=True)

    stage("load")
    try:
        document = load_artifact("picks_v2", PICKS)
        if live_odds is None:
            live_odds = load_artifact("live_odds", LIVE_ODDS)
        if document is None or live_odds is None:
            raise RuntimeError("required runtime artifact is missing from the database")
    except (OSError, json.JSONDecodeError) as exc:
        print(f"경량 시장 판정 입력 실패: {type(exc).__name__}: {exc}")
        return 1
    stage("decision")
    import starter_out
    # Before the decision, so that expired news never reaches a new record.
    news_changed = starter_out.attach_recent(document)
    document, changed = refresh_document(document, live_odds)
    unchanged_key = _unchanged_key(document, live_odds) if skip_unchanged else ""
    if skip_unchanged and not changed and not news_changed and _recently_unchanged(unchanged_key):
        print("경량 시장 판정 입력 동일 — 원장 재검증 생략")
        return 0
    observed_at = str(live_odds.get("generated_at") or "")
    try:
        runtime = PredictionRuntime(PREDICTION_LEDGER)
        stage("settlement")
        with runtime.ledger.verified_session():
            settled = settle_live_market_results(live_odds, runtime)
            stage("ledger")
            ledger_sync = record_live_market_revisions(
                document,
                observed_at,
                runtime,
            ) if changed else {"predictions": 0, "skipped": 0, "withheld": 0}
            ledger_sync["settlements"] = settled
            records = runtime.ui_records()
            market_records = runtime.market_records()
            from multi_market_recommendations import performance as market_performance
            prediction_performance = performance_index(records)
            market_summary = market_performance(market_records)
            summaries_changed = (
                document.get('prediction_performance') != prediction_performance
                or document.get('market_recommendation_performance') != market_summary)
            document['prediction_performance'] = prediction_performance
            document['market_recommendation_performance'] = market_summary
        from featured_pick import attach as attach_featured
        attached = int(attach_featured(document, runtime.featured_records()))
        from game_pick import attach as attach_game_picks
        attached += int(attach_game_picks(document, runtime.game_pick_records()))
        import absence_news
        import futurepick_previews
        attached += news_changed + absence_news.attach_recent(document) + futurepick_previews.attach_recent(
            document, runtime.game_pick_records())
        for game in [*(document.get("live") or []), *(document.get("past") or [])]:
            market_record = market_records.get(game.get('event_id') or event_id(game))
            if market_record is not None and game.get('market_prediction_record') != market_record:
                game['market_prediction_record'] = market_record
                attached += 1
            record = records.get(game.get("event_id") or event_id(game))
            if (record and record.get("result") != "pending"
                    and game.get("prediction_record") != record):
                game["prediction_record"] = record
                attached += 1
        if not changed and not settled and not attached and not summaries_changed:
            print("경량 시장 판정 변경 없음")
            if skip_unchanged:
                UNCHANGED_MARK.write_text(unchanged_key, encoding="utf-8")
            return 0
    except (LedgerCorruptionError, LedgerConflictError,
            LedgerLockTimeout, PredictionLedgerError) as exc:
        # A price can be shown only together with the immutable decision revision
        # that will later be settled. Retrying is safe because the ledger dedupes.
        print(f"경량 시장 판정 원장 실패: {type(exc).__name__}: {exc}")
        return 1
    document.setdefault("live_market_refresh", {})["ledger_sync"] = ledger_sync
    # The immutable ledger is no longer needed during large JSON serialization.
    # Keep only the UI records already attached to the document, not its full
    # feature history alongside the document and the new serialized payload.
    del runtime, records
    gc.collect()
    stage("persist")
    persist_artifact("picks_v2", document, PICKS)
    stage("complete")
    print(f"경량 시장 판정 {changed}경기 → runtime artifact picks_v2")
    return 0


def main(argv: list[str]) -> int:
    loop = int(argv[argv.index("--loop") + 1]) if "--loop" in argv else 0
    while True:
        result = refresh_once(skip_unchanged=True)
        if not loop:
            return result
        time.sleep(loop)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
