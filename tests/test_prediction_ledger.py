import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_decision import build_decision_snapshot, event_id  # noqa: E402
from prediction_ledger import (  # noqa: E402
    LedgerConflictError,
    LedgerCorruptionError,
    PredictionLedger,
    PredictionLedgerError,
)


UTC = timezone.utc
PREGAME_NOW = datetime(2026, 8, 28, 9, 30, tzinfo=UTC)
KICKOFF = "2026-08-28T19:00:00+09:00"
AS_OF = "2026-08-28T18:00:00+09:00"
MARKET_AT = "2026-08-28T17:59:00+09:00"


@pytest.mark.parametrize("database", [False, True])
def test_verified_session_reads_once_and_reverifies_after_unlock(tmp_path, monkeypatch, database):
    if database:
        monkeypatch.setenv("PROODD_DB_PATH", str(tmp_path / "runtime.sqlite3"))
    else:
        monkeypatch.delenv("PROODD_DB_PATH", raising=False)
    ledger = PredictionLedger(tmp_path / "ledger.jsonl", clock=lambda: PREGAME_NOW)
    original = ledger._read_verified_storage
    calls = []

    def read():
        calls.append(1)
        return original()

    monkeypatch.setattr(ledger, "_read_verified_storage", read)
    with ledger.verified_session():
        with ledger.verified_session():
            first = _game("first")
            _append(ledger, first, _snapshot(first))
        assert len(ledger.records()) == 1
        second = _game("second")
        _append(ledger, second, _snapshot(second))
        assert len(ledger.records()) == 2
        assert len(calls) == 1
    assert len(ledger.records()) == 2
    assert len(calls) == 2
    with pytest.raises(RuntimeError):
        with ledger.verified_session():
            raise RuntimeError("abort")
    assert not hasattr(ledger._session, "records")
    assert len(ledger.records()) == 2
    assert len(calls) == 4


def test_verified_session_does_not_cache_failed_write(tmp_path, monkeypatch):
    monkeypatch.delenv("PROODD_DB_PATH", raising=False)
    ledger = PredictionLedger(tmp_path / "ledger.jsonl", clock=lambda: PREGAME_NOW)
    with ledger.verified_session():
        original = ledger._write_records
        def fail(records):
            raise OSError("disk unavailable")
        monkeypatch.setattr(ledger, "_write_records", fail)
        game = _game()
        with pytest.raises(OSError):
            _append(ledger, game, _snapshot(game))
        assert ledger.records() == []
        monkeypatch.setattr(ledger, "_write_records", original)
        assert _append(ledger, game, _snapshot(game)).appended
        assert len(ledger.records()) == 1
    assert len(ledger.records()) == 1


def test_verified_session_rejects_corruption_after_unlock(tmp_path, monkeypatch):
    monkeypatch.delenv("PROODD_DB_PATH", raising=False)
    path = tmp_path / "ledger.jsonl"
    ledger = PredictionLedger(path, clock=lambda: PREGAME_NOW)
    with ledger.verified_session():
        game = _game()
        _append(ledger, game, _snapshot(game))
    record = json.loads(path.read_text(encoding="utf-8"))
    record["record_hash"] = "tampered"
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    with pytest.raises(LedgerCorruptionError):
        with ledger.verified_session():
            pytest.fail("corrupted ledger was accepted")
    assert not hasattr(ledger._session, "records")


def test_sqlite_ledger_verifies_one_snapshot_during_concurrent_commit(tmp_path, monkeypatch):
    from runtime_db import RuntimeDatabase

    with monkeypatch.context() as patch:
        patch.delenv("PROODD_DB_PATH", raising=False)
        fixture = PredictionLedger(tmp_path / "fixture.jsonl", clock=lambda: PREGAME_NOW)
        games = [_game(str(index)) for index in range(3)]
        expected = [_append(fixture, game, _snapshot(game)).record for game in games]

    db_path = tmp_path / "runtime.sqlite3"
    monkeypatch.setenv("PROODD_DB_PATH", str(db_path))
    writer = RuntimeDatabase(db_path)
    assert writer.mirror_prediction_records(expected[:2]) == 2
    # Existing rows may use noncanonical formatting while hashing the same value.
    legacy = json.dumps(expected[0], indent=2).replace(
        '"elo_delta": 18.4', '"elo_delta": 18.4' + "0" * 40
    )
    with writer.transaction() as connection:
        connection.execute("UPDATE prediction_records SET record_json=? WHERE ledger_sequence=1",
                           (legacy,))
    ledger = PredictionLedger(tmp_path / "ledger.jsonl")
    read_records = RuntimeDatabase.iter_prediction_records

    def append_during_read(db):
        for record in read_records(db):
            if record["ledger_sequence"] == 1:
                assert writer.mirror_prediction_records(expected[2:]) == 1
            yield record

    with monkeypatch.context() as patch:
        patch.setattr(RuntimeDatabase, "iter_prediction_records", append_during_read)
        assert ledger.records() == expected[:2]

    assert ledger.records() == expected
    tampered = dict(expected[0], features={"tampered": True})
    with writer.transaction() as connection:
        connection.execute("UPDATE prediction_records SET record_json=? WHERE ledger_sequence=1",
                           (json.dumps(tampered),))
    with pytest.raises(LedgerCorruptionError, match="invalid record hash at line 1"):
        with ledger.verified_session():
            pytest.fail("corrupted ledger was accepted")


def _game(source_id: str = "kbo-20260828-01") -> dict:
    return {
        "source_event_id": source_id,
        "year": 2026,
        "round": 92,
        "date": "08.28(금) 19:00",
        "league": "KBO",
        "sport": "bs",
        "home": "서울",
        "away": "부산",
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
            },
        ],
    }


def _snapshot(game: dict, as_of: str = AS_OF) -> dict:
    return build_decision_snapshot(game, as_of=as_of, built_at=as_of)


def _features(source_id: str = "kbo-20260828-01") -> dict:
    return {
        "source_event_id": source_id,
        "elo_delta": 18.4,
        "lineup_status": "confirmed",
        "rest_days": {"home": 1, "away": 0},
    }


def _append(ledger: PredictionLedger, game: dict, snapshot: dict):
    return ledger.append_prediction(
        game,
        snapshot,
        kickoff=KICKOFF,
        market_observed_at=MARKET_AT,
        features=_features(game["source_event_id"]),
    )


def test_production_ledger_reads_and_writes_only_sqlite(tmp_path, monkeypatch):
    database_path = tmp_path / "runtime.sqlite3"
    ledger_path = tmp_path / "predictions.jsonl"
    monkeypatch.setenv("PROODD_DB_PATH", str(database_path))

    ledger = PredictionLedger(ledger_path, clock=lambda: PREGAME_NOW)
    result = _append(ledger, _game(), _snapshot(_game()))

    assert result.appended is True
    assert not ledger_path.exists()
    assert len(PredictionLedger(ledger_path).records()) == 1


def test_prediction_record_uses_ai_ids_and_captures_complete_pregame_contract(tmp_path):
    game = _game()
    snapshot = _snapshot(game)
    ledger = PredictionLedger(tmp_path / "predictions.jsonl", clock=lambda: PREGAME_NOW)

    result = _append(ledger, game, snapshot)

    assert result.appended is True
    record = result.record
    assert record["record_type"] == "prediction"
    assert record["event_id"] == event_id(game)
    assert record["snapshot_id"] == snapshot["decision_id"]
    assert record["decision_id"] == snapshot["decision_id"]
    assert record["as_of"] == "2026-08-28T09:00:00.000000Z"
    assert record["kickoff"] == "2026-08-28T10:00:00.000000Z"
    assert record["market_observed_at"] == "2026-08-28T08:59:00.000000Z"
    assert record["features"]["lineup_status"] == "confirmed"
    assert record["model"] == snapshot["model"]
    assert record["versions"]["operating_model"] == snapshot["model"]["operating_version"]
    assert record["predictions"]["probability"] == snapshot["probability"]
    assert len(record["evidence_hash"]) == 64
    assert len(record["record_hash"]) == 64
    assert ledger.records() == [record]


def test_identical_retry_is_idempotent_but_same_snapshot_with_new_content_conflicts(tmp_path):
    game = _game()
    snapshot = _snapshot(game)
    ledger = PredictionLedger(tmp_path / "predictions.jsonl", clock=lambda: PREGAME_NOW)

    first = _append(ledger, game, snapshot)
    retry = _append(ledger, game, snapshot)

    assert retry.appended is False
    assert retry.record == first.record
    assert len((tmp_path / "predictions.jsonl").read_text(encoding="utf-8").splitlines()) == 1

    changed = dict(ledger._prediction_payload(snapshot))
    changed["action"] = "withhold"
    with pytest.raises(LedgerConflictError, match="conflicting rewrite"):
        ledger.append_prediction(
            game,
            snapshot,
            kickoff=KICKOFF,
            market_observed_at=MARKET_AT,
            features=_features(),
            predictions=changed,
        )


def test_prediction_batch_verifies_once_and_writes_once(tmp_path, monkeypatch):
    ledger = PredictionLedger(tmp_path / "batch.jsonl", clock=lambda: PREGAME_NOW)
    reads = 0
    writes = 0
    original_read = ledger._read_verified
    original_write = ledger._write_records

    def counted_read():
        nonlocal reads
        reads += 1
        return original_read()

    def counted_write(records):
        nonlocal writes
        writes += 1
        return original_write(records)

    monkeypatch.setattr(ledger, "_read_verified", counted_read)
    monkeypatch.setattr(ledger, "_write_records", counted_write)
    entries = []
    for index in range(25):
        game = _game(f"kbo-20260828-batch-{index:02d}")
        snapshot = _snapshot(game)
        entries.append({
            "game": game,
            "decision_snapshot": snapshot,
            "kickoff": KICKOFF,
            "market_observed_at": MARKET_AT,
            "features": _features(game["source_event_id"]),
        })

    results = ledger.append_predictions(entries)

    assert reads == 1
    assert writes == 1
    assert len(results) == 25
    assert all(result.appended for result in results)
    rows = (tmp_path / "batch.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 25
    assert [json.loads(row)["ledger_sequence"] for row in rows] == list(range(1, 26))


def test_prediction_batch_writes_nothing_when_any_entry_is_invalid(tmp_path):
    path = tmp_path / "atomic-batch.jsonl"
    ledger = PredictionLedger(path, clock=lambda: PREGAME_NOW)
    first = _game("kbo-20260828-valid")
    late = _game("kbo-20260828-late")
    entries = [
        {
            "game": first, "decision_snapshot": _snapshot(first),
            "kickoff": KICKOFF, "market_observed_at": MARKET_AT,
            "features": _features(first["source_event_id"]),
        },
        {
            "game": late, "decision_snapshot": _snapshot(late),
            "kickoff": AS_OF, "market_observed_at": MARKET_AT,
            "features": _features(late["source_event_id"]),
        },
    ]

    with pytest.raises(PredictionLedgerError, match="before kickoff"):
        ledger.append_predictions(entries)

    assert not path.exists()


def test_rejects_late_capture_and_invalid_information_times(tmp_path):
    game = _game()
    snapshot = _snapshot(game)
    after_kickoff = datetime(2026, 8, 28, 10, 0, tzinfo=UTC)
    ledger = PredictionLedger(tmp_path / "late.jsonl", clock=lambda: after_kickoff)

    with pytest.raises(PredictionLedgerError, match="at or after kickoff"):
        _append(ledger, game, snapshot)
    assert not (tmp_path / "late.jsonl").exists()

    valid_clock = PredictionLedger(tmp_path / "invalid-time.jsonl", clock=lambda: PREGAME_NOW)
    with pytest.raises(PredictionLedgerError, match="before kickoff"):
        valid_clock.append_prediction(
            game,
            snapshot,
            kickoff=AS_OF,
            market_observed_at=MARKET_AT,
            features=_features(),
        )
    with pytest.raises(PredictionLedgerError, match="market observation"):
        valid_clock.append_prediction(
            game,
            snapshot,
            kickoff=KICKOFF,
            market_observed_at="2026-08-28T18:01:00+09:00",
            features=_features(),
        )


def test_settlement_is_a_separate_idempotent_record_and_never_mutates_prediction(tmp_path):
    current = [PREGAME_NOW]
    game = _game()
    snapshot = _snapshot(game)
    ledger = PredictionLedger(tmp_path / "predictions.jsonl", clock=lambda: current[0])
    prediction = _append(ledger, game, snapshot).record
    current[0] = datetime(2026, 8, 28, 13, 0, tzinfo=UTC)

    settlement = ledger.append_settlement(
        snapshot["decision_id"],
        outcome={"winner": "home", "home_score": 5, "away_score": 2},
        settled_at="2026-08-28T21:45:00+09:00",
        source={"name": "official", "result_id": "result-01"},
    )
    retry = ledger.append_settlement(
        snapshot["decision_id"],
        outcome={"winner": "home", "home_score": 5, "away_score": 2},
        settled_at="2026-08-28T21:45:00+09:00",
        source={"name": "official", "result_id": "result-01"},
    )

    records = ledger.records()
    assert settlement.appended is True
    assert retry.appended is False
    assert [record["record_type"] for record in records] == ["prediction", "settlement"]
    assert records[0] == prediction
    assert records[1]["snapshot_id"] == prediction["snapshot_id"]
    assert records[1]["previous_record_hash"] == prediction["record_hash"]

    with pytest.raises(LedgerConflictError):
        ledger.append_settlement(
            snapshot["decision_id"],
            outcome={"winner": "away", "home_score": 2, "away_score": 5},
            settled_at="2026-08-28T21:45:00+09:00",
            source={"name": "official", "result_id": "result-01"},
        )


def test_settlement_cannot_be_recorded_before_prediction_kickoff(tmp_path):
    current = [PREGAME_NOW]
    game = _game()
    snapshot = _snapshot(game)
    ledger = PredictionLedger(tmp_path / "predictions.jsonl", clock=lambda: current[0])
    _append(ledger, game, snapshot)
    current[0] = datetime(2026, 8, 28, 11, 0, tzinfo=UTC)

    with pytest.raises(PredictionLedgerError, match="before kickoff"):
        ledger.append_settlement(
            snapshot["decision_id"],
            outcome={"winner": "home"},
            settled_at="2026-08-28T18:30:00+09:00",
            source={"name": "official"},
        )


def test_single_host_concurrent_refreshes_preserve_every_record_and_hash_chain(tmp_path):
    path = tmp_path / "concurrent.jsonl"
    inputs = []
    for index in range(12):
        game = _game(f"kbo-20260828-{index:02d}")
        inputs.append((game, _snapshot(game)))

    def capture(item):
        game, snapshot = item
        ledger = PredictionLedger(path, clock=lambda: PREGAME_NOW, lock_timeout=10)
        return _append(ledger, game, snapshot)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(capture, inputs))

    records = PredictionLedger(path).records()
    assert all(result.appended for result in results)
    assert len(records) == len(inputs)
    assert len({record["snapshot_id"] for record in records}) == len(inputs)
    assert [record["ledger_sequence"] for record in records] == list(range(1, 13))


def test_concurrent_same_revision_is_atomically_deduplicated(tmp_path):
    path = tmp_path / "same-revision.jsonl"
    game = _game()
    snapshots = [
        _snapshot(game, "2026-08-28T18:00:00+09:00"),
        _snapshot(game, "2026-08-28T18:01:00+09:00"),
    ]

    def capture(snapshot):
        ledger = PredictionLedger(path, clock=lambda: PREGAME_NOW, lock_timeout=10)
        return ledger.append_prediction(
            game,
            snapshot,
            kickoff=KICKOFF,
            market_observed_at=snapshot["as_of"],
            features=_features(),
            deduplication_key="same-observable-revision",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(capture, snapshots))

    assert sum(result.appended for result in results) == 1
    assert len(PredictionLedger(path).records()) == 1


def test_older_event_revision_cannot_append_after_a_newer_revision(tmp_path):
    path = tmp_path / "monotonic-event-revisions.jsonl"
    game = _game()
    newer_as_of = "2026-08-28T18:20:00+09:00"
    older_as_of = "2026-08-28T18:10:00+09:00"
    newer = _snapshot(game, newer_as_of)
    older = _snapshot(game, older_as_of)

    PredictionLedger(path, clock=lambda: PREGAME_NOW).append_prediction(
        game,
        newer,
        kickoff=KICKOFF,
        market_observed_at=newer_as_of,
        features=_features(),
    )

    with pytest.raises(LedgerConflictError, match="as_of regressed"):
        PredictionLedger(path, clock=lambda: PREGAME_NOW).append_prediction(
            game,
            older,
            kickoff=KICKOFF,
            market_observed_at=older_as_of,
            features=_features(),
        )

    records = PredictionLedger(path).records()
    assert len(records) == 1
    assert records[0]["snapshot_id"] == newer["decision_id"]


def test_tampered_line_is_detected_before_another_append(tmp_path):
    game = _game()
    ledger = PredictionLedger(tmp_path / "predictions.jsonl", clock=lambda: PREGAME_NOW)
    _append(ledger, game, _snapshot(game))
    path = tmp_path / "predictions.jsonl"
    row = json.loads(path.read_text(encoding="utf-8"))
    row["features"]["elo_delta"] = 999
    path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")

    with pytest.raises(LedgerCorruptionError, match="record hash"):
        ledger.records()

def test_batch_index_keeps_same_batch_deduplication_and_conflicts(tmp_path):
    ledger = PredictionLedger(tmp_path / 'indexed.jsonl', clock=lambda: PREGAME_NOW)
    game = _game('indexed')
    entry = dict(game=game, decision_snapshot=_snapshot(game), kickoff=KICKOFF,
                 market_observed_at=MARKET_AT, features=_features('indexed'))
    results = ledger.append_predictions([entry, entry])
    assert [row.appended for row in results] == [True, False]
    assert results[0].record == results[1].record
    assert not hasattr(ledger, '_batch_index')
    bad = dict(entry, features={'changed': True})
    with pytest.raises(LedgerConflictError):
        ledger.append_predictions([entry, bad])
    assert not hasattr(ledger, '_batch_index')
    assert len(ledger.records()) == 1
    assert not ledger.append_predictions([entry])[0].appended


def test_compact_ledger_verifies_everything_but_keeps_only_the_newest_bodies(tmp_path, monkeypatch):
    from prediction_runtime import _latest_predictions
    from runtime_db import RuntimeDatabase

    monkeypatch.setenv("PROODD_DB_PATH", str(tmp_path / "runtime.sqlite3"))
    ledger = PredictionLedger(tmp_path / "a.jsonl", clock=lambda: PREGAME_NOW)
    def write(target, source_id, minute, form=None):
        game = _game(source_id)
        as_of = f"2026-08-28T18:0{minute}:00+09:00"
        return target.append_prediction(game, _snapshot(game, as_of), kickoff=KICKOFF, market_observed_at=MARKET_AT,
                                        features={"form": form or minute}).record
    for source_id, minute in (("a", 1), ("a", 2), ("b", 3)):
        write(ledger, source_id, minute)
    whole = ledger.records()
    compact = PredictionLedger(tmp_path / "a.jsonl", clock=lambda: PREGAME_NOW, compact=True)
    rows = compact.records()
    assert ["features" in row for row in rows] == [False, True, True]
    assert [compact.full(row) for row in rows] == whole
    assert _latest_predictions(rows) == _latest_predictions(whole)
    # An identical retry of the released revision is still idempotent, and a rewrite still conflicts.
    assert write(compact, "a", 1) == whole[0]
    with pytest.raises(LedgerConflictError):
        write(compact, "a", 1, form=9)
    with RuntimeDatabase().transaction() as connection:
        connection.execute("UPDATE prediction_records SET record_json=? WHERE ledger_sequence=1",
                           (json.dumps({**whole[0], "features": {}}),))
    with pytest.raises(LedgerCorruptionError, match="changed after verification"):
        compact.full(rows[0])
    with pytest.raises(LedgerCorruptionError, match="invalid record hash at line 1"):
        compact.records()
