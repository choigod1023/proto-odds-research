"""Releasing verified ledger bodies must not change one published or recorded byte.

The reference run keeps whole ledger records and, for the full generator, verifies
the ledger again for every game, which is how both programs worked before.
"""
from contextlib import contextmanager
import copy
from datetime import datetime as RealDatetime, timedelta, timezone
import shutil
import sqlite3
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import generate_v2  # noqa: E402
import live_market_refresh as refresh  # noqa: E402
import prediction_ledger  # noqa: E402
import prediction_runtime  # noqa: E402
import runtime_db  # noqa: E402
from ai_decision import build_decision_snapshot, event_id  # noqa: E402
from prediction_ledger import LedgerCorruptionError, PredictionLedger  # noqa: E402
from prediction_runtime import PredictionRuntime, kickoff_utc, ledger_features  # noqa: E402
from wisetoto import GameRow  # noqa: E402

NOW = RealDatetime(2026, 9, 4, 3, tzinfo=timezone.utc)  # 12:00 KST
HOMES = ("LG", "두산", "SSG", "KT", "NC", "롯데")


class _Meta(type):
    def __instancecheck__(cls, value):
        return isinstance(value, RealDatetime)


class FixedDatetime(RealDatetime, metaclass=_Meta):
    current = NOW

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None) + timedelta(hours=9)


def _rows(index, home, day, clock, *, price=1.8, results=("경기전", "경기전")):
    fixture = {"date": f"09.{day:02d}({'금' if day == 4 else '목' if day == 3 else '토'}) {clock}",
               "sport": "bs", "league": "KBO", "home": home, "away": "삼성"}
    return [
        {**fixture, "game_no": f"{index}1", "market": "승패", "label": "", "n_way": 2,
         "odds": [price, 1.95], "result": results[0]},
        {**fixture, "game_no": f"{index}2", "market": "언더오버", "label": "U 8.5", "n_way": 2,
         "odds": [1.7, price + .25], "result": results[1]},
    ]


def _game(rows):
    first = rows[0]
    return {**{key: first[key] for key in ("date", "sport", "league", "home", "away")},
            "year": 2026, "round": 105, "status": "경기전", "no_model": True, "options": refresh._options(rows),
            "선발": {"home": "가투수", "away": "나투수", "note": "선수 자료 " * 40}}


def _record(runtime, rows, at, *, candidate=False):
    FixedDatetime.current = at
    game = _game(rows)
    stamp = at.isoformat()
    game["live_market_observed_at"] = stamp
    game["decision_snapshot"] = build_decision_snapshot(
        game, as_of=stamp, built_at=stamp, tipster_votes=[], market_observed_at=stamp)
    kickoff = kickoff_utc(refresh._game_kickoff(game, at))
    if not candidate:
        runtime.record_pregame(game, kickoff=kickoff, market_observed_at=stamp)
        return game
    features = ledger_features(game)
    option = game["options"][0]
    features["model_comparison"] = {
        "capture_kind": "prospective_same_snapshot", "learned_candidates": {
            "kept": {"status": "available", "selection_id": option["selection_id"],
                     "offer_id": option["offer_id"], "odds": option["배당"], "model_artifact_hash": "h"},
            "dropped": {"status": "unavailable", "reason": "x"}}}
    runtime.ledger.append_prediction(
        game, game["decision_snapshot"], kickoff=kickoff, market_observed_at=stamp, features=features,
        predictions=prediction_runtime._recorded_payload(game, game["decision_snapshot"], None))
    return game


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    for module in (generate_v2, refresh, prediction_ledger, runtime_db):
        monkeypatch.setattr(module, "datetime", FixedDatetime)
    monkeypatch.setattr(FixedDatetime, "current", NOW)
    monkeypatch.setattr(pd.Timestamp, "now", staticmethod(
        lambda tz=None: pd.Timestamp(NOW).tz_convert(tz) if tz
        else pd.Timestamp(NOW).tz_convert("Asia/Seoul").tz_localize(None)))
    path = tmp_path / "seed.sqlite3"
    monkeypatch.setenv("PROODD_DB_PATH", str(path))
    runtime = PredictionRuntime(tmp_path / "seed.jsonl")
    board, feed = [], {}
    for index, home in enumerate(HOMES, start=1):
        finished = index <= 3
        day, clock = (3, "18:30") if finished else (5, "17:00")
        start = RealDatetime(2026, 9, day, 9, tzinfo=timezone.utc)
        for step, price in enumerate((1.8, 1.84, 1.9)):
            rows = _rows(index, home, day, clock, price=price)
            at = start - timedelta(hours=34 - step)
            game = _record(runtime, rows, at, candidate=index == 1 and step == 2)
        board.append(game)
        # Finished games settle, one open price is unchanged and two moved.
        changed = _rows(index, home, day, clock, price=1.9 if index == 4 else 1.97,
                        results=("홈승", "오버") if finished else ("경기전", "경기전"))
        feed.update({row["game_no"]: row for row in (
            _rows(index, home, day, clock, price=1.9, results=("홈승", "오버")) if finished else changed)})
    # One product was already settled from an earlier, partial feed.
    assert refresh.settle_live_market_results(
        {"generated_at": "2026-09-03T14:00:00+00:00", "markets": {"105": {"21": feed["21"]}}}, runtime) == 1
    FixedDatetime.current = NOW
    database = runtime_db.RuntimeDatabase()
    database.store_artifact("picks_v2", {
        "generated_at": "2026-09-04T02:00:00+00:00", "rounds": [105], "live": board, "past": []})
    database.store_artifact("live_odds", {
        "generated_at": "2026-09-04T02:58:00+00:00", "rounds": [105], "markets": {"105": feed}, "history": {}})
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.close()
    return path


class PerGameRuntime(PredictionRuntime):
    """The generator without its one shared session: every append verifies again."""

    shared = False

    @contextmanager
    def settlement_session(self):
        if not self.shared:
            self.shared = True
            yield
            return
        with super().settlement_session():
            yield


@pytest.fixture
def verifications(monkeypatch):
    reads = []
    original = PredictionLedger._read_verified_storage
    monkeypatch.setattr(PredictionLedger, "_read_verified_storage",
                        lambda ledger: reads.append(ledger.path.stem) or original(ledger))
    return reads


def _stored(path):
    connection = sqlite3.connect(path)
    try:
        return {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("artifacts", "prediction_records", "fixture_history")}
    finally:
        connection.close()


def _both_ways(seeded, tmp_path, monkeypatch, run):
    outputs = {}
    for name in ("whole", "released"):
        path = tmp_path / f"{name}.sqlite3"
        shutil.copyfile(seeded, path)
        with monkeypatch.context() as patch:
            patch.setenv("PROODD_DB_PATH", str(path))
            for module in (generate_v2, refresh):
                patch.setattr(module, "PREDICTION_LEDGER", tmp_path / f"{name}.jsonl")
            if name == "whole":
                patch.setattr(prediction_runtime, "PredictionLedger",
                              lambda path, *, clock=None, **_: PredictionLedger(path, clock=clock))
                patch.setattr(generate_v2, "PredictionRuntime", PerGameRuntime)
            assert run() == 0
        outputs[name] = _stored(path)
    assert outputs["whole"] == outputs["released"]
    return outputs["released"], _stored(seeded)


def _added(after, before):
    return [row[1] for row in after["prediction_records"][len(before["prediction_records"]):]]


def test_live_refresh_stores_identical_bytes(seeded, tmp_path, monkeypatch):
    after, before = _both_ways(seeded, tmp_path, monkeypatch, refresh.refresh_once)
    assert after["artifacts"] != before["artifacts"]
    assert _added(after, before).count("settlement") == 3
    assert _added(after, before).count("prediction") >= 2
    assert "research_candidate_results" in "".join(row[-1] for row in after["prediction_records"])


def test_full_generator_stores_identical_bytes(seeded, tmp_path, monkeypatch, verifications):
    feed = runtime_db.RuntimeDatabase(seeded).get_artifact("live_odds")["markets"]["105"]
    tags = {"언더오버": "un"}
    rows = [GameRow(2026, 105, row["game_no"], row["date"], row["sport"], row["league"],
                    tags.get(row["market"], "hm"), row["label"],
                    row["home"] + (" 5" if row["result"] == "홈승" else ""),
                    ("3 " if row["result"] == "홈승" else "") + row["away"], "", row["odds"], row["result"], False)
            for row in feed.values()]
    monkeypatch.setattr(generate_v2, "_fetch", lambda *_: copy.deepcopy(rows))
    monkeypatch.setattr(generate_v2, "find_live_rounds", lambda *_: [105])
    monkeypatch.setattr(generate_v2, "starters", lambda refresh=False: {})
    monkeypatch.setattr(generate_v2.commentary_llm, "flush", lambda: None)
    verifications.clear()
    after, before = _both_ways(seeded, tmp_path, monkeypatch, generate_v2.main)
    # Once before any network work and once for the sync, however many games change.
    assert verifications.count("released") == 2
    assert verifications.count("whole") > 6
    assert after["artifacts"] != before["artifacts"]
    assert _added(after, before).count("prediction") == 3
    assert _added(after, before).count("settlement") == 3


def test_shared_session_verifies_once_and_keeps_no_bulky_inputs(seeded, tmp_path, verifications):
    runtime = PredictionRuntime(tmp_path / "seed.jsonl")
    whole = PredictionLedger(tmp_path / "seed.jsonl").records()
    board = runtime_db.RuntimeDatabase().get_artifact("picks_v2")["live"]
    stamp = NOW.isoformat()
    games = []
    for home in HOMES[3:]:
        game = next(game for game in board if game["home"] == home)
        game["options"] = refresh._options(_rows(9, home, 5, "17:00", price=2.05))
        game["decision_snapshot"] = build_decision_snapshot(
            game, as_of=stamp, built_at=stamp, tipster_votes=[], market_observed_at=stamp)
        games.append(game)
    verifications.clear()
    with runtime.settlement_session():
        counts = generate_v2._sync_prediction_runtime(runtime, games, observed_at=stamp)
    assert counts["predictions"] == 3 and counts["errors"] == 0
    assert len(verifications) == 1
    kept = runtime._cached_records()
    assert all("options" not in (row.get("features") or {}) for row in kept)
    assert all("player_context" not in (row.get("features") or {}) for row in kept)
    assert runtime.records()[:len(whole)] == whole
    assert runtime.records() == PredictionLedger(tmp_path / "seed.jsonl").records()


def test_released_newest_features_are_still_verified(seeded, tmp_path):
    runtime = PredictionRuntime(tmp_path / "seed.jsonl")
    newest = runtime._cached_latest()[next(iter(runtime._cached_latest()))]
    with sqlite3.connect(seeded) as connection:
        connection.execute("UPDATE prediction_records SET record_json=replace(record_json,'가투수','다투수') "
                           "WHERE ledger_sequence=?", (newest["ledger_sequence"],))
    connection.close()
    with pytest.raises(LedgerCorruptionError, match="changed after verification"):
        runtime.ledger.full(newest)
    with pytest.raises(LedgerCorruptionError, match="invalid record hash"):
        runtime.ledger.records()
