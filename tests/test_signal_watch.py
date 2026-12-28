import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import signal_watch as mod
from runtime_db import RuntimeDatabase


@pytest.fixture
def db(tmp_path):
    return RuntimeDatabase(tmp_path / "p.sqlite3")


def add(db, at, result="경기전", number="0001", sport="bk", league="KBL", family="언더오버", label="U 160.5",
        odds=(1.8, 1.76), home="서울SK", away="서울삼성", when="12.30(수) 19:00", n_way=2):
    with db.transaction() as connection:
        connection.execute("""INSERT INTO odds_snapshots (observed_at,season,round,game_no,sport,league,market_family,n_way,market_label,home,away,date_text,odds_json,result)
                              VALUES (?,2026,154,?,?,?,?,?,?,?,?,?,?,?)""",
                           (f"2026-12-{at}:00+00:00", number, sport, league, family, n_way, label, home, away, when, json.dumps(odds), result))


def scored(db):
    mod.collect(db)
    return [(row["signal"], row["side"], row["won"]) for row in db.get_document(mod.DOCUMENT)["rows"]]


def rerun(db):
    document = db.get_document(mod.DOCUMENT)
    document["generated_at"] = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    db.put_document(mod.DOCUMENT, document)
    return scored(db)


@pytest.mark.parametrize("family,first,last,result,side,won", [
    ("언더오버", "U 160.5", "U 162.5", "오버", 1, True),
    ("언더오버", "U 160.5", "U 158.5", "오버", 0, False),
    ("핸디캡", "H -3.5", "H -5.5", "핸디승", 0, True),
    ("핸디캡", "H -1.5", "H +1.5", "핸디승", 1, False),
])
def test_a_moved_basketball_line_points_the_way_it_moved(db, family, first, last, result, side, won):
    add(db, "30T00:00", family=family, label=first)
    add(db, "30T05:00", family=family, label=last)
    add(db, "30T12:00", result, family=family, label=last)
    assert scored(db) == [("basketball_line_move", side, won)]


def test_only_prices_until_thirty_minutes_before_the_start_count(db):
    add(db, "30T00:00")
    add(db, "30T09:31", label="U 170.5")  # The match starts at 10:00 UTC.
    add(db, "30T12:00", "오버", label="U 170.5")
    assert scored(db) == []


def test_a_result_for_a_line_we_never_priced_is_dropped(db):
    add(db, "30T00:00")
    add(db, "30T05:00", label="U 162.5")
    add(db, "30T12:00", "오버", label="U 164.5")
    assert scored(db) == []


def test_womens_volleyball_under_is_always_scored_and_mens_never(db):
    for number, league in (("0001", "KOVO여"), ("0002", "KOVO남")):
        add(db, "30T00:00", number=number, sport="vl", league=league, label="U 180.5")
        add(db, "30T12:00", "언더", number=number, sport="vl", league=league, label="U 180.5")
    assert scored(db) == [("women_volleyball_under", 0, True)]


def test_football_needs_two_changes_and_a_large_move_on_one_line(db):
    steps = {"0001": [(1.9, 1.7), (1.8, 1.78), (1.7, 1.9)], "0002": [(1.9, 1.7), (1.7, 1.9)], "0003": [(1.8, 1.78), (1.79, 1.79), (1.78, 1.8)]}
    for number, prices in steps.items():
        for hour, odds in enumerate(prices):
            add(db, f"30T0{hour}:00", number=number, sport="sc", league="K리그1", label="U 2.5", odds=odds)
        add(db, "30T12:00", "언더", number=number, sport="sc", league="K리그1", label="U 2.5")
    assert scored(db) == [("football_price_move", 0, True)]


def test_later_runs_resume_and_score_each_product_once(db):
    add(db, "30T00:00")
    add(db, "30T05:00", label="U 162.5")
    assert scored(db) == []
    add(db, "30T11:00", "3쿼터", label="U 162.5")
    assert rerun(db) == []
    add(db, "30T12:00", "오버", label="U 162.5")
    add(db, "30T12:30", "오버", label="U 162.5")
    assert rerun(db) == [("basketball_line_move", 1, True)]
    assert rerun(db) == [("basketball_line_move", 1, True)]
    assert mod.collect(db)["signals"] is None  # Not due yet.


def test_the_year_is_the_one_closest_to_the_observation():
    seen = datetime(2026, 12, 31, 3, tzinfo=timezone.utc)
    assert mod.start_of("01.01(금) 14:00", seen).year == 2027
    assert mod.start_of("12.30(수) 19:00", datetime(2027, 1, 1, tzinfo=timezone.utc)).year == 2026
    assert mod.start_of("미정", seen) is None


def observation(index, won, family="언더오버"):
    start = (datetime(2027, 1, 1, tzinfo=timezone.utc) + timedelta(hours=index)).isoformat()
    return {"signal": "women_volleyball_under", "match": f"KOVO여|가|나|{start}", "family": family, "odds": 1.8, "chance": .5, "won": won}


def test_the_verdict_uses_the_first_matches_only_and_counts_a_match_once():
    rows = [observation(index, index % 5 != 0) for index in range(119)]
    name = "women_volleyball_under"
    assert mod.summary(name, rows + [observation(0, True, "핸디캡")])["verdict"] == "collecting"
    rows.append(observation(119, True))
    assert mod.summary(name, rows)["verdict"] == "beats_price"
    assert mod.summary(name, rows + [observation(200 + index, False) for index in range(500)])["verdict"] == "beats_price"


@pytest.mark.parametrize("league,name", [("KBO", "korea_japan_one_run"), ("NPB", "korea_japan_one_run"), ("MLB", "mlb_one_run")])
@pytest.mark.parametrize("result,won", [("①", True), ("홈승", False), ("홈패", False)])
def test_a_one_run_game_is_scored_on_the_middle_price(db, result, won, league, name):
    game = dict(sport="bs", league=league, family="승①패", label="승①패", odds=(2.45, 3.2, 2.33), n_way=3)
    add(db, "30T00:00", **game)
    add(db, "30T12:00", result, **game)
    assert scored(db) == [(name, 1, won)]
    stored = db.get_document(mod.DOCUMENT)["rows"][0]
    assert stored["odds"] == 3.2
    assert stored["chance"] == round(mod.shin([2.45, 3.2, 2.33])[1], 4)


def test_other_three_way_products_and_leagues_are_not_scored_as_one_run_games(db):
    for number, league, family in (("0001", "KBL", "승⑤패"), ("0002", "WBC", "승①패"), ("0003", "K리그1", "승무패")):
        game = dict(number=number, sport="bs", league=league, family=family, label=family, odds=(2.4, 3.2, 2.4), n_way=3)
        add(db, "30T00:00", **game)
        add(db, "30T12:00", "홈승", **game)
    assert scored(db) == []
