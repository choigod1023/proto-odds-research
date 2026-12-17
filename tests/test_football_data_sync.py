import csv
from datetime import date
from pathlib import Path
import sys

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import football_data_sync as sync
from runtime_db import RuntimeDatabase


HEADER = ("\ufeffDiv,Date,HomeTeam,AwayTeam,FTHG,FTAG,FTR,"
          "AvgH,AvgD,AvgA,AvgCH,AvgCD,AvgCA,B365H,B365D,B365A\r\n")
GAME = 'E0,21/08/2026,"Club, A",B,3,0,H,1.2,6,14,1.18,7,15,1.21,6.5,13\r\n'
DRAW = "E0,22/08/26,C,D,0,0,D,,,,3,3.1,2.5,,,\r\n"


def test_july_rollover():
    assert sync.seasons(date(2026, 6, 30)) == ("2526", "2425")
    assert sync.seasons(date(2026, 7, 1)) == ("2627", "2526")


def test_parse_completed_results_and_prices():
    rows = sync.parse_csv(HEADER + GAME + DRAW + "E0,23/08/26,X,Y,,,\n"
                          + GAME.replace("E0", "E1") + GAME.replace("3,0,H", "3,0,D"),
                          "E0", "stamp")
    assert len(rows) == 2
    assert rows[0] == {
        "league": "E0", "date": "2026-08-21", "home": "Club, A", "away": "B",
        "FTHG": 3, "FTAG": 0, "FTR": "H", "observed_at": "stamp",
        "AvgH": 1.2, "AvgD": 6, "AvgA": 14, "AvgCH": 1.18, "AvgCD": 7,
        "AvgCA": 15, "B365H": 1.21, "B365D": 6.5, "B365A": 13,
    }
    assert rows[1]["date"] == "2026-08-22"
    assert rows[1]["AvgH"] is None and rows[1]["AvgCA"] == 2.5


@pytest.mark.parametrize("use_db", [True, False])
def test_upsert_preserves_other_matches_and_missing_prices(tmp_path, monkeypatch, use_db):
    monkeypatch.setattr(sync, "OUT", tmp_path / "raw")
    db = RuntimeDatabase(tmp_path / "db.sqlite") if use_db else None
    first = sync.parse_csv(HEADER + GAME + DRAW + GAME, "E0", "first")
    updated = GAME.replace("3,0,H,1.2,", "0,1,A,,").replace("1.18", "1.19")
    sync.save_matches(db, "2627", "E0", first)
    sync.save_matches(db, "2627", "E0", sync.parse_csv(HEADER + updated, "E0", "second"))
    if use_db:
        assert not sync.OUT.exists()
        rows = list(db.iter_dataset("football_data_2627_E0"))
    else:
        with (sync.OUT / "2627_E0.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert rows[0]["FTR"] == "A" and int(rows[0]["FTAG"]) == 1
    assert float(rows[0]["AvgH"]) == 1.2 and float(rows[0]["AvgCH"]) == 1.19
    assert [r["observed_at"] for r in rows] == ["second", "first"]


def test_failed_sources_do_not_stop_cycle_or_replace_last_good(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PROODD_DB_PATH", str(tmp_path / "runtime.sqlite"))
    monkeypatch.setattr(sync, "seasons", lambda today: ("2627", "2526"))
    db = RuntimeDatabase()
    sync.save_matches(db, "2627", "E0", sync.parse_csv(HEADER + GAME, "E0", "first"))
    urls = []

    def get(session, url, timeout):
        urls.append(url)
        if url.endswith("2627/E0.csv"):
            raise requests.Timeout()
        response = requests.Response()
        response.status_code = 404 if url.endswith("/E1.csv") else 200
        response._content = (HEADER + DRAW).encode() if url.endswith("2526/E0.csv") else b"<html>"
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    assert sync.main() == 0
    assert urls == [f"https://www.football-data.co.uk/mmz4281/{season}/{code}.csv"
                    for season in ("2627", "2526")
                    for code in ("E0", "E1", "SP1", "I1", "D1", "F1", "N1")]
    assert "Timeout" in capsys.readouterr().out
    assert list(db.iter_dataset("football_data_2627_E0"))[0]["observed_at"] == "first"
    assert list(db.iter_dataset("football_data_2526_E0"))[0]["FTR"] == "D"
    assert db.dataset_metadata("football_data_2627_SP1") is None


def test_all_network_failures_return_success_without_db(tmp_path, monkeypatch):
    monkeypatch.delenv("PROODD_DB_PATH", raising=False)
    monkeypatch.setattr(sync, "OUT", tmp_path / "raw")

    def offline(*args, **kwargs):
        raise requests.ConnectionError()

    monkeypatch.setattr(requests.Session, "get", offline)
    assert sync.main() == 0
    assert not sync.OUT.exists()
