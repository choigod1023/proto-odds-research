from datetime import datetime, timezone
import copy
import json
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_decision import build_decision_snapshot  # noqa: E402
from prediction_ledger import LedgerConflictError  # noqa: E402
from prediction_runtime import (  # noqa: E402
    PredictionRuntime,
    attach_score_forecast,
    kickoff_utc,
    ledger_features,
    tally_prediction_records,
)


UTC = timezone.utc


def game() -> dict:
    return {
        "year": 2026,
        "round": 92,
        "date": "08.28(금) 19:00",
        "league": "KBO",
        "sport": "bs",
        "home": "서울",
        "away": "부산",
        "lam_home": 4.7,
        "lam_away": 3.9,
        "lam_src": "league/team blend",
        "form_home": {"last10": "7승 3패"},
        "form_away": {"last10": "4승 6패"},
        "선발": {
            "home": "김선발",
            "away": "박선발",
            "updated_at": "2026-08-28T17:00:00+09:00",
            "unavailable": {"home": [{"name": "이부상"}], "away": []},
        },
        "options": [
            {
                "market": "승패",
                "label": "",
                "line": None,
                "게임번호": "10",
                "선택": "승",
                "배당": 1.65,
                "시장확률": 0.61,
                "모델확률": 0.64,
                "적중": None,
            },
            {
                "market": "승패",
                "label": "",
                "line": None,
                "게임번호": "10",
                "선택": "패",
                "배당": 2.05,
                "시장확률": 0.39,
                "모델확률": 0.36,
                "적중": None,
            },
        ],
    }


def snapshot(value: dict, as_of: str) -> None:
    value["decision_snapshot"] = build_decision_snapshot(
        value, as_of=as_of, built_at=as_of
    )


@pytest.mark.parametrize('batch', [False, True])
@pytest.mark.parametrize('captured', [False, True])
def test_retry_capture_clock_does_not_rewrite_same_decision(tmp_path, batch, captured):
    value = game()
    value['research_player_inputs'] = {
        'version': 'pregame-player-capture-v1', 'affects_probability': False,
        'training_eligible': False, 'status': 'unavailable',
        'reason': 'missing_player_document', 'observed_at': '2026-08-28T09:00:01Z',
    }
    if captured:
        value['research_player_inputs'].update(
            status='captured', reason='requires_feature_provenance_review',
            source_updated_at='2026-08-28T08:40:31Z', source='official',
            starters={'home': {'name': 'A'}, 'away': {'name': 'B'}})
    snapshot(value, '2026-08-28T09:00:00Z')
    path = tmp_path / 'retry.jsonl'
    def record(runtime, row):
        entry = dict(game=row, kickoff='2026-08-28T10:00:00Z',
                     market_observed_at='2026-08-28T09:00:00Z')
        return runtime.record_pregame_batch([entry])[0] if batch else runtime.record_pregame(**entry)
    clock = lambda: datetime(2026, 8, 28, 9, 5, tzinfo=UTC)
    assert record(PredictionRuntime(path, clock=clock), value).appended
    original = path.read_bytes()
    retry = copy.deepcopy(value)
    retry['research_player_inputs']['observed_at'] = '2026-08-28T09:04:01Z'
    # Audit build time is also different, while decision ID stays the same.
    retry['decision_snapshot']['audit']['built_at'] = '2026-08-28T09:04:01Z'
    assert record(PredictionRuntime(path, clock=clock), retry) is None
    assert path.read_bytes() == original
    # A real context change must still be rejected under the old ID.
    retry['research_player_inputs']['reason'] = 'stale_player_context'
    with pytest.raises(LedgerConflictError):
        record(PredictionRuntime(path, clock=clock), retry)
    assert path.read_bytes() == original
    if captured:
        retry = copy.deepcopy(value)
        retry['research_player_inputs']['source_updated_at'] = '2026-08-28T09:02:00Z'
        with pytest.raises(LedgerConflictError):
            record(PredictionRuntime(path, clock=clock), retry)
        assert path.read_bytes() == original


def test_naive_generator_kickoff_is_localized_as_kst():
    naive = pd.Timestamp("2026-08-28 19:00")
    assert kickoff_utc(naive) == "2026-08-28T10:00:00+00:00"


def test_score_forecast_is_compact_json_and_never_affects_probability():
    value = game()
    payload = attach_score_forecast(value)

    assert payload["status"] == "shadow"
    assert payload["affects_probability"] is False
    assert payload["expected_scores"]["unit"] == "runs"
    assert len(payload["top_scorelines"]) == 3
    assert "probability_matrix" not in payload
    json.dumps(payload, allow_nan=False)

    features = ledger_features(value)
    assert features["player_context"]["starters_and_availability"]["home"] == "김선발"
    json.dumps(features, allow_nan=False)


def test_unknown_sport_makes_only_score_forecast_unavailable():
    value = game()
    value["sport"] = "unknown"
    payload = attach_score_forecast(value)
    assert payload["status"] == "unavailable"
    assert payload["affects_probability"] is False


def test_cron_deduplicates_same_revision_but_appends_changed_odds(tmp_path):
    current = [datetime(2026, 8, 28, 9, 5, tzinfo=UTC)]
    runtime = PredictionRuntime(
        tmp_path / "pregame.jsonl", clock=lambda: current[0]
    )
    value = game()
    attach_score_forecast(value)
    snapshot(value, "2026-08-28T09:00:00+00:00")
    first = runtime.record_pregame(
        value,
        kickoff="2026-08-28T10:00:00+00:00",
        market_observed_at="2026-08-28T09:00:00+00:00",
    )

    current[0] = datetime(2026, 8, 28, 9, 25, tzinfo=UTC)
    snapshot(value, "2026-08-28T09:20:00+00:00")
    duplicate = runtime.record_pregame(
        value,
        kickoff="2026-08-28T10:00:00+00:00",
        market_observed_at="2026-08-28T09:20:00+00:00",
    )

    value["options"][0]["배당"] = 1.60
    value["options"][0]["시장확률"] = 0.63
    current[0] = datetime(2026, 8, 28, 9, 35, tzinfo=UTC)
    snapshot(value, "2026-08-28T09:30:00+00:00")
    changed = runtime.record_pregame(
        value,
        kickoff="2026-08-28T10:00:00+00:00",
        market_observed_at="2026-08-28T09:30:00+00:00",
    )

    assert first is not None and first.appended
    assert duplicate is None
    assert changed is not None and changed.appended
    assert len([r for r in runtime.records() if r["record_type"] == "prediction"]) == 2


def test_refresh_reads_complete_ledger_only_once(tmp_path, monkeypatch):
    current = [datetime(2026, 8, 28, 9, 5, tzinfo=UTC)]
    runtime = PredictionRuntime(
        tmp_path / "pregame.jsonl", clock=lambda: current[0]
    )
    reads = 0
    original_records = runtime.ledger.records

    def counted_records():
        nonlocal reads
        reads += 1
        return original_records()

    monkeypatch.setattr(runtime.ledger, "records", counted_records)
    value = game()
    attach_score_forecast(value)
    snapshot(value, "2026-08-28T09:00:00+00:00")

    runtime.record_pregame(
        value,
        kickoff="2026-08-28T10:00:00+00:00",
        market_observed_at="2026-08-28T09:00:00+00:00",
    )
    current[0] = datetime(2026, 8, 28, 9, 25, tzinfo=UTC)
    snapshot(value, "2026-08-28T09:20:00+00:00")
    runtime.record_pregame(
        value,
        kickoff="2026-08-28T10:00:00+00:00",
        market_observed_at="2026-08-28T09:20:00+00:00",
    )
    runtime.ui_records()

    assert reads == 1


def test_scoped_projections_match_full_views_and_follow_appends(tmp_path, monkeypatch):
    current = [datetime(2026, 8, 28, 9, 5, tzinfo=UTC)]
    runtime = PredictionRuntime(tmp_path / 'scoped.jsonl', clock=lambda: current[0])
    events = []
    for home in ('서울', '인천'):
        value = game()
        value['home'] = home
        snapshot(value, '2026-08-28T09:00:00+00:00')
        result = runtime.record_pregame(value, kickoff='2026-08-28T10:00:00+00:00',
                                        market_observed_at='2026-08-28T09:00:00+00:00')
        events.append(result.record['event_id'])
    import prediction_runtime as module
    original = module._latest_predictions
    calls = []
    monkeypatch.setattr(module, '_latest_predictions',
                        lambda records: (calls.append(True), original(records))[1])
    runtime._latest_cache = None
    for projection in (runtime.ui_records, runtime.market_records,
                       runtime.featured_records, runtime.candidate_records):
        full = projection()
        assert projection(events={events[0]}) == {
            key: value for key, value in full.items() if key == events[0]}
        assert projection(events=set()) == {}
    assert len(calls) == 1
    current[0] = datetime(2026, 8, 28, 12, tzinfo=UTC)
    runtime.settle_latest(events[0], outcome={'result': 'hit'},
                          settled_at=current[0].isoformat(), source={'name': 'proto_official'})
    assert runtime.ui_records(events={events[0]})[events[0]]['result'] == 'hit'
    assert runtime.ui_records()[events[1]]['result'] == 'pending'


@pytest.mark.parametrize('name', ['ui_records', 'market_records', 'featured_records', 'candidate_records'])
def test_each_scoped_projection_filters_nonempty_verified_records(tmp_path, name):
    from featured_pick import VERSION
    from prediction_ledger import LedgerCorruptionError
    path = tmp_path / 'all-projections.jsonl'
    runtime = PredictionRuntime(path, clock=lambda: datetime(2026, 8, 28, 9, 5, tzinfo=UTC))
    for home in ('서울', '인천'):
        value = game()
        value['home'] = home
        snapshot(value, '2026-08-28T09:00:00+00:00')
        runtime.ledger.append_prediction(value, value['decision_snapshot'],
            kickoff='2026-08-28T10:00:00+00:00', market_observed_at='2026-08-28T09:00:00+00:00',
            predictions={'action': 'market_reference', 'featured_pick': {'version': VERSION},
                'market_recommendations': {'version': 'multi-market-recommendations-v1', 'items': [
                    dict(selection_id='under', offer_id='total', market='언더오버', line=8.5,
                         selection='언더', odds=1.8, game_no='11')]}},
            features={'model_comparison': {'capture_kind': 'prospective_same_snapshot',
                'learned_candidates': {'synthetic': {'status': 'available'}}}})
    runtime = PredictionRuntime(path)
    project = getattr(runtime, name)
    full = project()
    assert len(full) == 2
    event = next(iter(full))
    assert project(events={event}) == {event: full[event]}
    assert project(events=set()) == {}

    # Filtering display rows must never become permission to skip verification.
    lines = path.read_text(encoding='utf-8').splitlines()
    corrupted = json.loads(lines[0])
    corrupted['features']['tampered'] = True
    path.write_text(json.dumps(corrupted, ensure_ascii=False)+'\n'+lines[1]+'\n', encoding='utf-8')
    with pytest.raises(LedgerCorruptionError):
        getattr(PredictionRuntime(path), name)(events=set())


def test_latest_pregame_revision_is_settled_idempotently_and_tallied(tmp_path):
    current = [datetime(2026, 8, 28, 9, 5, tzinfo=UTC)]
    runtime = PredictionRuntime(
        tmp_path / "pregame.jsonl", clock=lambda: current[0]
    )
    value = game()
    attach_score_forecast(value)
    snapshot(value, "2026-08-28T09:00:00+00:00")
    runtime.record_pregame(
        value,
        kickoff="2026-08-28T10:00:00+00:00",
        market_observed_at="2026-08-28T09:00:00+00:00",
    )
    event_id = value["event_id"]

    current[0] = datetime(2026, 8, 28, 12, 0, tzinfo=UTC)
    first = runtime.settle_latest(
        event_id,
        outcome={"result": "hit", "score": [5, 2]},
        settled_at="2026-08-28T11:55:00+00:00",
        source={"name": "proto_official", "round": 92},
    )
    current[0] = datetime(2026, 8, 28, 12, 30, tzinfo=UTC)
    duplicate = runtime.settle_latest(
        event_id,
        outcome={"result": "hit", "score": [5, 2]},
        settled_at="2026-08-28T12:25:00+00:00",
        source={"name": "proto_official", "round": 92},
    )

    assert first is not None and first.appended
    assert duplicate is None
    records = runtime.ui_records()
    assert records[event_id]["result"] == "hit"
    assert records[event_id]["score_forecast"]["status"] == "shadow"
    tally = tally_prediction_records(records)
    assert records[event_id]["recommendation_status"] == "pass"
    assert records[event_id]["automatic_recommendation"] is False
    assert tally["n"] == 0 and tally["roi"] is None
    assert tally["passes"]["wins"] == 1
    assert tally["passes"]["roi"] == pytest.approx(0.65)
    mixed = tally_prediction_records({**records, "old": {"result": "miss", "odds": 1.5}})
    assert mixed["n"] == 1 and mixed["roi"] == -1
    assert mixed["passes"] == tally["passes"]

    correction = runtime.settle_latest(
        event_id,
        outcome={"result": "miss", "score": [2, 5]},
        settled_at="2026-08-28T12:25:00+00:00",
        source={"name": "proto_official", "round": 92},
    )
    assert correction is not None and correction.appended
    assert runtime.ui_records()[event_id]["result"] == "miss"


def test_settlement_batch_verifies_once_and_matches_single_results(tmp_path, monkeypatch):
    current = [datetime(2026, 8, 28, 9, 5, tzinfo=UTC)]
    runtimes = [PredictionRuntime(tmp_path / name, clock=lambda: current[0])
                for name in ("single.jsonl", "batch.jsonl")]
    events = []
    for i in range(12):
        value = game()
        value["home"] = f"team-{i}"
        snapshot(value, "2026-08-28T09:00:00+00:00")
        events.append(value["event_id"])
        for runtime in runtimes:
            runtime.record_pregame(value, kickoff="2026-08-28T10:00:00+00:00",
                                   market_observed_at="2026-08-28T09:00:00+00:00")
    current[0] = datetime(2026, 8, 28, 12, 0, tzinfo=UTC)
    calls = [0, 0]
    for i, runtime in enumerate(runtimes):
        original = runtime.ledger._read_verified_storage
        def counted(original=original, i=i):
            calls[i] += 1
            return original()
        monkeypatch.setattr(runtime.ledger, "_read_verified_storage", counted)
    entries = [dict(event_id=event, outcome={"result": "hit"},
                    settled_at="2026-08-28T11:55:00+00:00", source="proto_official")
               for event in events]
    for entry in entries:
        runtimes[0].settle_latest(**entry)
    assert len(runtimes[1].settle_latest_batch(entries)) == 12
    assert calls == [12, 1]
    assert runtimes[1].settle_latest_batch(entries) == []
    # A new lock acquisition must check for another process's corrections,
    # even when this caller repeats its own unchanged inputs.
    assert calls == [12, 2]
    assert runtimes[0].ui_records() == runtimes[1].ui_records()
    assert runtimes[0].ledger.records() == runtimes[1].ledger.records()


def test_settlement_batch_failure_does_not_write_partial_results(tmp_path):
    from prediction_ledger import PredictionLedgerError
    current = [datetime(2026, 8, 28, 9, 5, tzinfo=UTC)]
    runtime = PredictionRuntime(tmp_path / "ledger.jsonl", clock=lambda: current[0])
    value = game()
    snapshot(value, "2026-08-28T09:00:00+00:00")
    result = runtime.record_pregame(value, kickoff="2026-08-28T10:00:00+00:00",
                                    market_observed_at="2026-08-28T09:00:00+00:00")
    current[0] = datetime(2026, 8, 28, 12, 0, tzinfo=UTC)
    valid = dict(snapshot_id=result.record["snapshot_id"], outcome={"result": "hit"},
                 settled_at="2026-08-28T11:55:00+00:00", source="proto_official")
    with pytest.raises(PredictionLedgerError):
        runtime.ledger.append_settlements([valid, {**valid, "snapshot_id": "missing"}])
    assert len(runtime.ledger.records()) == 1
    assert runtime.ledger.append_settlements([valid])[0].appended


def test_older_job_is_rejected_if_it_finishes_after_a_newer_revision(tmp_path):
    current = [datetime(2026, 8, 28, 9, 25, tzinfo=UTC)]
    runtime = PredictionRuntime(
        tmp_path / "pregame.jsonl", clock=lambda: current[0]
    )
    newer = game()
    newer["options"][0]["배당"] = 1.60
    newer["options"][0]["시장확률"] = 0.63
    attach_score_forecast(newer)
    snapshot(newer, "2026-08-28T09:20:00+00:00")
    runtime.record_pregame(
        newer,
        kickoff="2026-08-28T10:00:00+00:00",
        market_observed_at="2026-08-28T09:20:00+00:00",
    )

    older = copy.deepcopy(game())
    attach_score_forecast(older)
    snapshot(older, "2026-08-28T09:10:00+00:00")
    current[0] = datetime(2026, 8, 28, 9, 30, tzinfo=UTC)
    with pytest.raises(LedgerConflictError, match="as_of regressed"):
        runtime.record_pregame(
            older,
            kickoff="2026-08-28T10:00:00+00:00",
            market_observed_at="2026-08-28T09:10:00+00:00",
        )

    record = runtime.ui_records()[newer["event_id"]]
    assert record["odds"] == 1.60


def test_revision_guard_compares_timezone_offsets_by_utc_instant(tmp_path):
    current = [datetime(2026, 8, 28, 9, 25, tzinfo=UTC)]
    runtime = PredictionRuntime(
        tmp_path / "pregame.jsonl", clock=lambda: current[0]
    )
    newer = game()
    newer["options"][0]["배당"] = 1.60
    newer["options"][0]["시장확률"] = 0.63
    attach_score_forecast(newer)
    snapshot(newer, "2026-08-28T09:20:00+00:00")
    runtime.record_pregame(
        newer,
        kickoff="2026-08-28T10:00:00+00:00",
        market_observed_at="2026-08-28T09:20:00+00:00",
    )

    older = copy.deepcopy(game())
    attach_score_forecast(older)
    snapshot(older, "2026-08-28T17:10:00+09:00")  # 08:10Z
    current[0] = datetime(2026, 8, 28, 9, 30, tzinfo=UTC)
    with pytest.raises(LedgerConflictError, match="as_of regressed"):
        runtime.record_pregame(
            older,
            kickoff="2026-08-28T19:00:00+09:00",
            market_observed_at="2026-08-28T17:10:00+09:00",
        )

    assert runtime.ui_records()[newer["event_id"]]["odds"] == 1.60
