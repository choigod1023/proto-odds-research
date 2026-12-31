"""Runtime glue for score forecasts and the immutable pregame ledger.

The low-level modules deliberately stay reusable. This module defines the
operational revision rule: a cron refresh only appends when the observable
inputs or published decision changed, and the last revision before kickoff is
the one shown and settled.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from recommendation_policy import recorded_recommendation_fields
from featured_pick import VERSION as FEATURED_VERSION, choose_for_ledger as choose_featured
from game_pick import VERSIONS as GAME_PICK_VERSIONS, choose as choose_game_pick
from prediction_ledger import AppendResult, PredictionLedger, PredictionLedgerError
from operating_model_capture import capture as capture_model_comparison
from score_scenarios import ScoreForecastError, forecast_from_lambdas


KST = ZoneInfo("Asia/Seoul")


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _safe_json(value: Any) -> Any:
    """Convert known data-frame/numpy scalars without admitting NaN."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return round(value, 6) if math.isfinite(value) else None
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=KST).astimezone(timezone.utc).isoformat()
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, Mapping):
        return {str(key): _safe_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe_json(item) for item in value]
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _safe_json(item())
        except (TypeError, ValueError):
            pass
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        try:
            return str(isoformat())
        except (TypeError, ValueError):
            pass
    return str(value)


def kickoff_utc(value: Any) -> str:
    """Treat a naive generator timestamp as KST and return UTC ISO-8601."""

    if hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime()
    if not isinstance(value, datetime):
        raise ValueError("kickoff must be a datetime-like value")
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=KST)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def attach_score_forecast(game: dict[str, Any]) -> dict[str, Any]:
    """Attach a compact, JSON-safe shadow forecast without changing the pick."""

    home = game.get("lam_home")
    away = game.get("lam_away")
    if home is None or away is None:
        payload = {
            "status": "unavailable",
            "affects_probability": False,
            "reason": "score_model_unavailable",
        }
        game["score_forecast"] = payload
        return payload
    try:
        forecast = forecast_from_lambdas(
            str(game.get("sport") or ""),
            float(home),
            float(away),
            top_n=3,
        )
    except (ScoreForecastError, TypeError, ValueError) as exc:
        payload = {
            "status": "unavailable",
            "affects_probability": False,
            "reason": "unsupported_or_invalid_score_model",
            "detail": str(exc),
        }
        game["score_forecast"] = payload
        return payload

    payload = {
        "status": "shadow",
        "affects_probability": False,
        "source": game.get("lam_src"),
        "scenario_status": "baseline_only",
        "scenario_note": (
            "선발·결장 영향량을 검증하기 전이라 현재는 기본 스코어 분포만 표시합니다."
        ),
        **_safe_json(forecast.to_dict(include_matrix=False)),
    }
    game["score_forecast"] = payload
    return payload


def ledger_features(game: Mapping[str, Any]) -> dict[str, Any]:
    """Freeze model inputs and explanatory player/team context seen pregame."""

    options = [
        {
            "selection_id": row.get("selection_id"),
            "offer_id": row.get("offer_id"),
            "market": row.get("market"),
            "label": row.get("label"),
            "line": row.get("line"),
            "selection": row.get("선택"),
            "odds": row.get("배당"),
            "market_probability": row.get("시장확률"),
            "score_model_probability": row.get("모델확률"),
            "residual_model_probability": row.get("잔차모델확률"),
            "final_probability": row.get("최종확률"),
        }
        for row in game.get("options", [])
    ]
    features = _safe_json({
        "fixture": {key: game.get(key) for key in (
            "sport", "league", "home", "away", "year", "round", "date",
            "source_event_id", "match_id")},
        **({"tipster_hybrid": game["tipster_hybrid"]} if game.get("tipster_hybrid") else {}),
        **({'market_recommendations': game['market_recommendations']}
           if game.get('market_recommendations') else {}),
        **({"research_player_inputs": game["research_player_inputs"]}
           if "research_player_inputs" in game else {}),
        "score_inputs": {
            "home": game.get("lam_home"),
            "away": game.get("lam_away"),
            "source": game.get("lam_src"),
        },
        "score_forecast": game.get("score_forecast"),
        "team_context": {
            "home_form": game.get("form_home"),
            "away_form": game.get("form_away"),
            "head_to_head": game.get("h2h"),
            "market_context": game.get("시장문맥"),
        },
        "player_context": {
            "starters_and_availability": game.get("선발"),
            "lineup_profile": game.get("라인업"),
            "lineup_note": game.get("라인업메모"),
        },
        "options": options,
    })
    if game.get('research_kbo_daily_state') is not None:
        # Frozen state has a canonical content hash. Six-decimal UI rounding
        # would invalidate it and silently disable every KBO candidate.
        try:
            body=json.dumps(game['research_kbo_daily_state'],ensure_ascii=False,allow_nan=False)
            if len(body.encode('utf8'))<=16384:
                features['research_kbo_daily_state']=json.loads(body)
        except (ValueError,TypeError):
            pass
    features['candidate_market_observed_at']=(game.get('live_market_observed_at')
        or (game.get('decision_snapshot') or {}).get('market_observed_at'))
    features["model_comparison"] = capture_model_comparison(game.get("decision_snapshot"), features)
    from baseball_candidate_runtime import capture as capture_baseball_candidates
    features['model_comparison']['learned_candidates']=capture_baseball_candidates(game.get('decision_snapshot') or {},features)
    return features


def prediction_payload(game: Mapping[str, Any]) -> dict[str, Any]:
    snapshot = game.get("decision_snapshot") or {}
    selected = next((
        row for row in game.get("options", [])
        if row.get("selection_id") == snapshot.get("selection_id")
    ), None)
    return _safe_json({
        **recorded_recommendation_fields(snapshot),
        "action": snapshot.get("action"),
        "selection_id": snapshot.get("selection_id"),
        "offer_id": snapshot.get("offer_id"),
        "market": selected.get("market") if selected else None,
        "label": selected.get("label") if selected else None,
        "selection": selected.get("선택") if selected else None,
        "odds": selected.get("배당") if selected else None,
        "probability": (snapshot.get("probability") or {}).get("final"),
        "probability_detail": snapshot.get("probability") or {},
        "gate_codes": snapshot.get("gate_codes") or [],
        "score_forecast": game.get("score_forecast"),
        **({'market_recommendations': game['market_recommendations']}
           if game.get('market_recommendations') else {}),
    })


def _recorded_payload(game, snapshot, existing):
    payload = prediction_payload(game)
    # An identical legacy snapshot ID cannot acquire new content retroactively.
    if existing is not None and existing["snapshot_id"] == snapshot.get("decision_id"):
        featured = (existing.get("predictions") or {}).get("featured_pick")
        game_pick = (existing.get("predictions") or {}).get("game_pick")
    else:
        featured = choose_featured(game, snapshot)
        game_pick = choose_game_pick(game)
    if featured:
        payload["featured_pick"] = _safe_json(featured)
    if game_pick:
        payload["game_pick"] = _safe_json(game_pick)
    return payload


def _deduplication_key(signature, predictions, existing):
    """Absence news can be withdrawn. Chain that change to the revision before it, so that
    returning to earlier content (A, B, A) is a new record instead of a duplicate of the first."""
    said = lambda payload: ((payload or {}).get("game_pick") or {}).get("starter_out")
    if existing is None or said(predictions) == said(existing.get("predictions")):
        return signature
    return hashlib.sha256(f"{existing['snapshot_id']}:{signature}".encode("utf-8")).hexdigest()


def _requires_featured_cutoff(predictions, existing):
    return bool(predictions.get("featured_pick")
                or ((existing or {}).get("predictions") or {}).get("featured_pick"))


def _latest_predictions(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    def instant(value: object) -> datetime:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return datetime.min.replace(tzinfo=timezone.utc)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return datetime.min.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    latest: dict[str, dict[str, Any]] = {}
    for record in records:
        if record.get("record_type") == "prediction":
            current = latest.get(record["event_id"])
            order = (instant(record.get("as_of")), int(record.get("ledger_sequence") or 0))
            current_order = (
                instant(current.get("as_of")),
                int(current.get("ledger_sequence") or 0),
            ) if current else (datetime.min.replace(tzinfo=timezone.utc), 0)
            if current is None or order >= current_order:
                latest[record["event_id"]] = record
    return latest


def _projection_features(features: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a recorded revision's features that projections and settlement read.

    Everything else, mostly player context and option rows, is only compared when
    the fixture gets a new revision; `PredictionLedger.full` reads it back then.
    """
    features = features or {}
    comparison = features.get("model_comparison") or {}
    return {
        "fixture": features.get("fixture"),
        "model_comparison": {
            "capture_kind": comparison.get("capture_kind"),
            "learned_candidates": {
                name: arm for name, arm in (comparison.get("learned_candidates") or {}).items()
                if isinstance(arm, Mapping) and arm.get("status") == "available"},
        },
    }


def _revision_signature(
    *,
    event_id: str,
    input_revision_hash: str | None,
    predictions: Mapping[str, Any],
    model: Mapping[str, Any],
    features: Mapping[str, Any],
) -> str:
    # Research capture records when THIS process inspected an already collected
    # document. A retry at another wall clock is not a new observable input.
    # Keep the first capture verbatim in the ledger; ignore only this audit clock
    # for revision comparison, never source_updated_at/status/content changes.
    signature_features = dict(features)
    # Derived controls and their source clocks do not create a new observable
    # revision. Their actual inputs already live in the original features.
    signature_features.pop("model_comparison", None)
    signature_features.pop('candidate_market_observed_at',None)
    capture = features.get("research_player_inputs")
    if (isinstance(capture, Mapping)
            and capture.get("version") == "pregame-player-capture-v1"
            and capture.get("affects_probability") is False
            and capture.get("training_eligible") is False):
        signature_features["research_player_inputs"] = {
            key: value for key, value in capture.items() if key != "observed_at"
        }
    probability = predictions.get("probability_detail") or predictions.get("probability") or {}
    if not isinstance(probability, Mapping):
        probability = {"final": probability}
    payload = {
        "event_id": event_id,
        "input_revision_hash": input_revision_hash,
        **recorded_recommendation_fields(predictions),
        "action": predictions.get("action"),
        "selection_id": predictions.get("selection_id"),
        "offer_id": predictions.get("offer_id"),
        "final_probability": probability.get("final"),
        "artifact_hash": model.get("artifact_hash"),
        **({"featured_pick": predictions["featured_pick"]} if predictions.get("featured_pick") else {}),
        **({"game_pick": predictions["game_pick"]} if predictions.get("game_pick") else {}),
        "features_hash": hashlib.sha256(
            _canonical_json(signature_features).encode("utf-8")
        ).hexdigest(),
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


class PredictionRuntime:
    """Revision-aware facade over PredictionLedger."""

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.ledger = PredictionLedger(path, clock=clock, compact=True,
                                       newest_features=_projection_features)
        # A refresh can evaluate hundreds of markets. Reading and verifying the
        # complete JSONL hash chain for every game made that loop quadratic and
        # kept picks_v2.json stale for many minutes. A runtime is single-use in
        # the generators, so load the immutable ledger once and extend the
        # in-memory view after successful appends.
        self._record_cache: list[dict[str, Any]] | None = None
        self._latest_cache: dict[str, dict[str, Any]] | None = None
        self._settlement_cache: dict[str, dict[str, Any]] | None = None

    def _cached_records(self) -> list[dict[str, Any]]:
        if self._record_cache is None:
            self._record_cache = self.ledger.records()
        return self._record_cache

    def _cached_latest(self) -> dict[str, dict[str, Any]]:
        if self._latest_cache is None:
            self._latest_cache = _latest_predictions(self._cached_records())
        return self._latest_cache

    def _remember(self, result: AppendResult) -> None:
        if not result.appended:
            return
        record = self.ledger.released(result.record)
        self._cached_records().append(record)
        if record.get("record_type") == "prediction":
            self._cached_latest()[record["event_id"]] = record
        elif record.get('record_type') == 'settlement' and self._settlement_cache is not None:
            self._settlement_cache[record['snapshot_id']] = record

    def _cached_settlements(self):
        if self._settlement_cache is None:
            self._settlement_cache = {r['snapshot_id']:r for r in self._cached_records()
                                      if r.get('record_type')=='settlement'}
        return self._settlement_cache

    @contextmanager
    def settlement_session(self):
        """Read/merge/write one current state under the existing process lock."""
        # Release the previous view first: two copies of the ledger do not fit.
        self._record_cache = None
        self._latest_cache = None
        self._settlement_cache = None
        with self.ledger.verified_session():
            self._record_cache = self.ledger.records()
            yield

    @staticmethod
    def _prepare_settlement(prior, incoming, settled_at):
        normalized = _safe_json(incoming)
        if prior is not None:
            current_time = datetime.fromisoformat(str(settled_at).replace('Z','+00:00')) if not isinstance(settled_at,datetime) else settled_at
            previous_value = prior['settled_at']
            previous_time = (datetime.fromisoformat(previous_value.replace('Z','+00:00'))
                             if not isinstance(previous_value,datetime) else previous_value)
            if current_time.utcoffset() is None:
                raise PredictionLedgerError('settlement clock requires a timezone')
            if current_time < previous_time:
                return None
            old = prior.get('outcome') or {}
            merged = {**old, **normalized}
            # Independent products and research arms arrive in partial feeds.
            # A winner-only writer must not erase already confirmed products.
            for name in ('market_recommendation_results','research_candidate_results'):
                if name in old or name in normalized:
                    merged[name] = {**(old.get(name) or {}), **(normalized.get(name) or {})}
            if old.get('result') in {'hit','miss','void'} and normalized.get('result') not in {'hit','miss','void'}:
                merged['result'] = old['result']
            normalized = merged
            if normalized == old:
                return None
        # Include the prior revision, allowing a valid A→B→A official correction.
        content = normalized if prior is None else [prior['settlement_version'], normalized]
        version = 'official-'+hashlib.sha256(_canonical_json(content).encode('utf-8')).hexdigest()[:16]
        return normalized, version

    def records(self) -> list[dict[str, Any]]:
        return [self.ledger.full(record) for record in self._cached_records()]

    def record_count(self) -> int:
        return len(self._cached_records())

    def prediction(self, snapshot_id: str | None) -> dict[str, Any] | None:
        record = next((row for row in reversed(self._cached_records())
                       if row.get("record_type") == "prediction" and row.get("snapshot_id") == snapshot_id), None)
        return self.ledger.full(record) if record is not None else None

    def record_pregame(
        self,
        game: Mapping[str, Any],
        *,
        kickoff: str | datetime,
        market_observed_at: str | datetime,
    ) -> AppendResult | None:
        snapshot = game.get("decision_snapshot") or {}
        existing = self._cached_latest().get(snapshot.get("event_id"))
        predictions = _recorded_payload(game, snapshot, existing)
        features = ledger_features(game)
        new_signature = _revision_signature(
            event_id=str(snapshot.get("event_id") or ""),
            input_revision_hash=snapshot.get("input_revision_hash"),
            predictions=predictions,
            model=snapshot.get("model") or {},
            features=features,
        )
        if existing is not None:
            old_signature = _revision_signature(
                event_id=existing["event_id"],
                input_revision_hash=existing.get("input_revision_hash"),
                predictions=existing.get("predictions") or {},
                model=existing.get("model") or {},
                features=self.ledger.full(existing).get("features") or {},
            )
            if old_signature == new_signature:
                return None
        result = self.ledger.append_prediction(
            game,
            snapshot,
            kickoff=kickoff,
            market_observed_at=market_observed_at,
            features=features,
            predictions=predictions,
            deduplication_key=_deduplication_key(new_signature, predictions, existing),
            freeze_at_t30=_requires_featured_cutoff(predictions, existing),
        )
        self._remember(result)
        return result

    def record_pregame_batch(
        self,
        entries: list[Mapping[str, Any]],
    ) -> list[AppendResult | None]:
        """Record a live refresh batch with one ledger verification/write.

        Results are aligned with ``entries``; an unchanged observable revision
        remains ``None`` just like :meth:`record_pregame`.
        """
        results: list[AppendResult | None] = [None] * len(entries)
        pending: list[dict[str, Any]] = []
        indexes: list[int] = []
        latest = self._cached_latest()
        for index, entry in enumerate(entries):
            game = entry["game"]
            snapshot = game.get("decision_snapshot") or {}
            existing = latest.get(snapshot.get("event_id"))
            predictions = _recorded_payload(game, snapshot, existing)
            features = ledger_features(game)
            new_signature = _revision_signature(
                event_id=str(snapshot.get("event_id") or ""),
                input_revision_hash=snapshot.get("input_revision_hash"),
                predictions=predictions,
                model=snapshot.get("model") or {},
                features=features,
            )
            if existing is not None:
                old_signature = _revision_signature(
                    event_id=existing["event_id"],
                    input_revision_hash=existing.get("input_revision_hash"),
                    predictions=existing.get("predictions") or {},
                    model=existing.get("model") or {},
                    features=self.ledger.full(existing).get("features") or {},
                )
                if old_signature == new_signature:
                    continue
            pending.append({
                "game": game,
                "decision_snapshot": snapshot,
                "kickoff": entry["kickoff"],
                "market_observed_at": entry["market_observed_at"],
                "features": features,
                "predictions": predictions,
                "deduplication_key": _deduplication_key(new_signature, predictions, existing),
                "freeze_at_t30": _requires_featured_cutoff(predictions, existing),
            })
            indexes.append(index)

        appended = self.ledger.append_predictions(pending)
        for index, result in zip(indexes, appended):
            results[index] = result
            self._remember(result)
        return results

    def settle_latest(
        self,
        event_id: str,
        *,
        outcome: Mapping[str, Any],
        settled_at: str | datetime,
        source: Mapping[str, Any] | str,
        expected_snapshot_id: str | None = None,
    ) -> AppendResult | None:
        with self.settlement_session():
            return self._settle_latest_locked(event_id,outcome=outcome,settled_at=settled_at,source=source,
                                              expected_snapshot_id=expected_snapshot_id)

    def _settle_latest_locked(self,event_id,*,outcome,settled_at,source,expected_snapshot_id=None):
        prediction = self._cached_latest().get(event_id)
        if prediction is None:
            return None
        if expected_snapshot_id is not None and prediction['snapshot_id'] != expected_snapshot_id:
            return None
        prepared = self._prepare_settlement(self._cached_settlements().get(prediction['snapshot_id']),outcome,settled_at)
        if prepared is None:
            return None
        normalized_outcome, settlement_version = prepared
        result = self.ledger.append_settlement(
            prediction["snapshot_id"],
            outcome=normalized_outcome,
            settled_at=settled_at,
            source=_safe_json(source),
            settlement_version=settlement_version,
        )
        self._remember(result)
        return result

    def _latest_for_events(self, events=None):
        """Project only the requested fixtures from the fully verified index."""
        return ((event, prediction) for event, prediction in self._cached_latest().items()
                if events is None or event in events)

    def candidate_records(self, *, events=None) -> dict[str, dict[str, Any]]:
        """Tiny projection from the already verified cache, including abstains.

        Only timely prospective learned forecasts qualify. No second ledger
        load, result lookup, historical feature rebuild or wallet write occurs.
        """
        result={}
        for event,prediction in self._latest_for_events(events):
            comp=(prediction.get('features') or {}).get('model_comparison') or {}
            arms={n:a for n,a in (comp.get('learned_candidates') or {}).items()
                  if isinstance(a,Mapping) and a.get('status')=='available'}
            if not arms or comp.get('capture_kind')!='prospective_same_snapshot':
                continue
            try:
                start=datetime.fromisoformat(prediction['kickoff'].replace('Z','+00:00'))
                times=[datetime.fromisoformat(prediction[k].replace('Z','+00:00')) for k in ('as_of','captured_at')]
                if any(t.utcoffset() is None or t>=start-timedelta(minutes=30) for t in times):
                    continue
            except (KeyError,ValueError,TypeError):
                continue
            result[event]={'snapshot_id':prediction['snapshot_id'],
                           'predictions':prediction.get('predictions') or {},'arms':arms}
        return result

    def settle_latest_batch(self, entries: list[Mapping[str, Any]]) -> list[AppendResult]:
        """Resolve exact latest revisions, then verify/write the ledger only once."""
        with self.settlement_session():
            return self._settle_latest_batch_locked(entries)

    def _settle_latest_batch_locked(self, entries):
        latest = self._cached_latest()
        settlements = dict(self._cached_settlements())
        pending = []
        for entry in entries:
            prediction = latest.get(entry["event_id"])
            if prediction is None:
                continue
            if entry.get('expected_snapshot_id') is not None and entry['expected_snapshot_id'] != prediction['snapshot_id']:
                continue
            prepared = self._prepare_settlement(settlements.get(prediction['snapshot_id']),entry['outcome'],entry['settled_at'])
            if prepared is None:
                continue
            outcome, version = prepared
            pending.append({"snapshot_id": prediction["snapshot_id"],
                            "outcome": outcome, "settled_at": entry["settled_at"],
                            "source": _safe_json(entry["source"]),
                            "settlement_version": version})
            settlements[prediction['snapshot_id']] = pending[-1]
        results = self.ledger.append_settlements(pending)
        for result in results:
            self._remember(result)
        return results

    def featured_records(self, *, events=None) -> dict[str, dict[str, Any]]:
        return self._pick_records("featured_pick", (FEATURED_VERSION,), events)

    def game_pick_records(self, *, events=None) -> dict[str, dict[str, Any]]:
        return self._pick_records("game_pick", GAME_PICK_VERSIONS, events)

    def _pick_records(self, field, versions, events):
        settlements = self._cached_settlements()
        result = {}
        for event, prediction in self._latest_for_events(events):
            pick = (prediction.get("predictions") or {}).get(field) or {}
            if pick.get("version") not in versions:
                continue
            kickoff = datetime.fromisoformat(prediction["kickoff"])
            cutoff = kickoff - timedelta(minutes=30)
            if any(datetime.fromisoformat(prediction[field]) >= cutoff
                   for field in ("as_of", "captured_at", "market_observed_at")):
                continue
            settlement = settlements.get(prediction["snapshot_id"]) or {}
            grade = (settlement.get("outcome") or {}).get(field + "_result")
            fixture = (prediction.get("features") or {}).get("fixture") or {}
            result[event] = dict(pick=pick, result=grade, prediction_snapshot_id=prediction["snapshot_id"],
                                 league=fixture.get("league"),
                                 captured_at=prediction["captured_at"], kickoff=prediction["kickoff"],
                                 settled_at=settlement.get("settled_at"))
        return result

    def market_records(self, *, events=None) -> dict[str, dict[str, Any]]:
        """Independent actual market recommendations, including winner abstains."""
        settlements = self._cached_settlements()
        result = {}
        for event, prediction in self._latest_for_events(events):
            payload = prediction.get('predictions') or {}
            markets = payload.get('market_recommendations') or {}
            if markets.get('version') != 'multi-market-recommendations-v1' or not markets.get('items'):
                continue
            try:
                cutoff = datetime.fromisoformat(prediction['kickoff'].replace('Z','+00:00'))-timedelta(minutes=30)
                if any(datetime.fromisoformat(prediction[k].replace('Z','+00:00')) >= cutoff for k in ('as_of','captured_at')):
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            outcome = (settlements.get(prediction['snapshot_id']) or {}).get('outcome') or {}
            result[event] = {'prediction_snapshot_id': prediction['snapshot_id'],
                'event_id': event, 'fixture': (prediction.get('features') or {}).get('fixture') or {},
                'captured_at': prediction['captured_at'], 'kickoff': prediction['kickoff'],
                'market_recommendations': markets,
                'market_recommendation_options': [dict(selection_id=i['selection_id'], offer_id=i['offer_id'],
                    market=i['market'], label=i.get('label') or '', line=i['line'], 선택=i['selection'],
                    배당=i['odds'], 게임번호=i['game_no']) for i in markets['items']],
                'market_recommendation_results': outcome.get('market_recommendation_results') or {},
                'settled_at': (settlements.get(prediction['snapshot_id']) or {}).get('settled_at')}
        return result

    def ui_records(self, *, events=None) -> dict[str, dict[str, Any]]:
        settlements = self._cached_settlements()
        result: dict[str, dict[str, Any]] = {}
        for event_id, prediction in self._latest_for_events(events):
            payload = prediction.get("predictions") or {}
            if payload.get("action") != "market_reference":
                continue
            settlement = settlements.get(prediction["snapshot_id"])
            outcome = (settlement or {}).get("outcome") or {}
            result[event_id] = {
                "prediction_snapshot_id": prediction["snapshot_id"],
                **recorded_recommendation_fields(payload),
                "selection_id": payload.get("selection_id"),
                "offer_id": payload.get("offer_id"),
                "market": payload.get("market"),
                "label": payload.get("label") or "",
                "selection": payload.get("selection"),
                "odds": payload.get("odds"),
                "probability": payload.get("probability"),
                "captured_at": prediction.get("captured_at"),
                "kickoff": prediction.get("kickoff"),
                "fixture": (prediction.get("features") or {}).get("fixture") or {},
                "result": outcome.get("result") or "pending",
                "score_forecast": payload.get("score_forecast"),
                **({'market_recommendations': payload['market_recommendations'],
                    'market_recommendation_results': outcome.get('market_recommendation_results') or {}}
                   if payload.get('market_recommendations') else {}),
                **({"settled_at": settlement.get("settled_at")} if settlement else {}),
            }
        return result


def tally_prediction_records(records: Mapping[str, Mapping[str, Any]]) -> dict | None:
    settled = [row for row in records.values() if row.get("result") in {"hit", "miss"}]
    if not settled:
        return None
    passes = [row for row in settled if row.get("recommendation_status") == "pass"]
    summary = _tally([row for row in settled if row.get("recommendation_status") != "pass"])
    if passes:
        summary["passes"] = _tally(passes)
    return summary


def _tally(settled):
    wins = sum(row.get("result") == "hit" for row in settled)
    priced = [
        row for row in settled
        if isinstance(row.get("odds"), (int, float))
        and math.isfinite(float(row["odds"]))
        and float(row["odds"]) > 1.0
    ]
    profits = [
        float(row["odds"]) - 1.0 if row["result"] == "hit" else -1.0
        for row in priced
    ]
    return {
        "n": len(settled),
        "wins": wins,
        "hit_rate": wins / len(settled) if settled else None,
        "priced_n": len(priced),
        "average_odds": (
            sum(float(row["odds"]) for row in priced) / len(priced)
            if priced else None
        ),
        "roi": sum(profits) / len(profits) if profits else None,
    }


__all__ = [
    "PredictionRuntime",
    "attach_score_forecast",
    "kickoff_utc",
    "ledger_features",
    "prediction_payload",
    "tally_prediction_records",
]
