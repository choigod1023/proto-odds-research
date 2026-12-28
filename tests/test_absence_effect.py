import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import absence_effect as mod
import absence_news
import absence_tracker
from runtime_datasets import RESULT_SCHEMA
from runtime_db import RuntimeDatabase

START = "2026-12-30T19:00:00"  # 10:00 UTC


def tracked(at, player, status, previous=None, team="서울SK", league="KBL"):
    return {"league": league, "team": team, "player": player, "status": status, "previous": previous,
            "observed_at": f"2026-12-{at}:00+00:00", "event_type": "status_change"}


def article(at, player, published, team="서울SK"):
    return {"league": "KBL", "team": team, "player": player, "observed_at": f"2026-12-{at}:00+00:00",
            "published_at": f"2026-12-{published}:00+00:00", "report_id": f"{at}{player}"}


FIRST = tracked("28T00:00", "오래된", "결장")


def kinds(tracker, reports=()):
    return [(row["kind"], row["team"], row["at"].strftime("%dT%H:%M")) for row in mod.news(tracker, reports)]


def test_players_already_out_at_the_first_reading_are_not_news_but_their_return_is():
    assert kinds([FIRST]) == []
    assert kinds([FIRST, tracked("29T00:00", "오래된", "복귀", "결장")]) == [("back", "서울SK", "29T00:00")]


def test_each_absence_is_news_once_across_sources_and_status_changes():
    rows = [FIRST, tracked("30T03:00", "김가상", "출전 불투명"), tracked("30T04:00", "김가상", "결장", "출전 불투명")]
    assert kinds(rows) == [("out", "서울SK", "30T03:00")]
    assert kinds(rows, [article("30T02:00", "김가상", "30T01:00")]) == [("out", "서울SK", "30T02:00")]
    assert kinds([FIRST], [article("30T02:00", "오래된", "30T01:00")]) == []


def test_late_articles_and_unexplained_removals_are_not_news():
    assert kinds([FIRST], [article("30T02:00", "김가상", "29T01:00")]) == []
    assert kinds([FIRST, tracked("30T02:00", "오래된", "목록에서 빠짐", "결장")]) == []


@pytest.fixture
def db(tmp_path):
    base = RuntimeDatabase(tmp_path / "p.sqlite3")
    with base.transaction() as connection:
        connection.execute(RESULT_SCHEMA.split(";")[0])
    return base


def add_game(db, number="0001", home="서울SK", away="서울삼성", score=(70, 80), start=START,
             odds=(("30T01:00", 1.5, 2.2), ("30T04:00", 1.8, 1.8), ("30T09:00", 2.2, 1.5), ("30T10:30", 9.0, 1.01))):
    with db.transaction() as connection:
        connection.execute("INSERT INTO match_results VALUES ('proto',2026,154,?,?,'KBL','bk',?,?,?,?,'2026-12-30T12:00:00+00:00','confirmed')",
                           (number, start, home, away, *score))
        for at, one, two in odds:
            connection.execute("""INSERT INTO odds_snapshots (observed_at,season,round,game_no,sport,league,market_family,n_way,market_label,home,away,date_text,odds_json,result)
                                  VALUES (?,2026,154,?,'bk','KBL','승패',2,'',?,?,'',?,'경기전')""",
                               (f"2026-12-{at}:00+00:00", number, home, away, json.dumps([one, two])))


def measured(db, *rows):
    with db.connect() as connection:
        return mod.measure(connection, mod.news([FIRST, *rows], []))


def test_the_opponent_is_scored_at_the_first_price_after_the_news_and_the_last_before_the_start(db):
    add_game(db)
    (row,), skipped = measured(db, tracked("30T03:00", "김가상", "결장"))
    assert (row["side"], row["odds"], row["won"], skipped) == ("away", 1.8, True, {})
    assert row["chance"] == 0.5 and row["before"] == pytest.approx(1.5 / 3.7, abs=1e-4)
    assert row["close"] == pytest.approx(2.2 / 3.7, abs=1e-4)  # The price seen after the start is ignored.


def test_a_return_scores_the_players_own_team(db):
    add_game(db)
    (row,), _ = measured(db, tracked("30T03:00", "오래된", "복귀", "결장"))
    assert (row["side"], row["won"]) == ("home", False)


@pytest.mark.parametrize("rows,reason", [
    ([tracked("30T03:00", "김가상", "결장"), tracked("30T03:30", "박시험", "결장", team="서울삼성")], "both_sides"),
    ([tracked("30T09:30", "김가상", "결장")], "no_price_after_news"),
])
def test_unclear_matches_are_counted_not_guessed(db, rows, reason):
    add_game(db)
    assert measured(db, *rows) == ([], {reason: 1})


def test_news_belongs_to_the_next_match_only_and_expires(db):
    add_game(db)
    add_game(db, "0002", start="2026-12-31T19:00:00", odds=(("30T05:00", 1.5, 2.2),))
    assert len(measured(db, tracked("30T03:00", "김가상", "결장"))[0]) == 1
    assert measured(db, tracked("28T01:00", "김가상", "결장", team="서울삼성"))[0][0]["start"].startswith("2026-12-30")
    assert measured(db, tracked("30T11:00", "김가상", "결장", team="부산KCC")) == ([], {})


def test_no_verdict_before_the_fixed_number_of_matches():
    game = {"won": True, "chance": 0.5, "close": 0.6, "odds": 1.8}
    lost = dict(game, won=False)
    assert mod.summary([]) ["verdict"] == mod.summary([game] * (mod.MIN_GAMES - 1))["verdict"] == "collecting"
    assert mod.summary([game] * 70 + [lost] * 30)["verdict"] == "news_beats_price"
    assert mod.summary([game] * 30 + [lost] * 70)["verdict"] == "price_beats_news"
    assert mod.summary([game, lost] * 50)["verdict"] == "no_difference"


def test_collect_reads_both_streams_stores_a_summary_and_waits(db):
    add_game(db)
    keys = ("league", "team", "player", "status", "observed_at")
    db.append_events(absence_tracker.STREAM, [FIRST, tracked("30T03:00", "김가상", "결장")], identity_keys=keys)
    db.append_events(absence_news.STREAM, [article("30T02:30", "김가상", "30T02:00")], identity_keys=("report_id",))
    assert mod.collect(db) == {"games": 1, "verdict": "collecting", "news": 1, "skipped": {}, "errors": {}}
    saved = db.get_document(mod.DOCUMENT)
    assert saved["rows"][0]["news_at"] == "2026-12-30T02:30:00+00:00" and saved["summary"]["by_sport"]["basketball"]["games"] == 1
    assert saved["summary"]["after_open"]["games"] == 1  # A price was on sale before the news.
    assert "김가상" not in json.dumps(saved, ensure_ascii=False)
    assert mod.collect(db)["games"] is None
