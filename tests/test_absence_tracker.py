import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import absence_news
import absence_tracker as mod
from runtime_db import RuntimeDatabase

NOW = datetime(2026, 12, 25, 6, tzinfo=timezone.utc)  # 15:00 KST
GAME = {"sport": "bk", "league": "KBL", "home": "서울SK", "away": "서울삼성", "year": 2026, "date": "12.25(금) 16:30"}


def card(player, code, team, at="12. 25. 14:00", position="G"):
    return (f"<button><div><div><span>{player}</span><span>{position}</span></div><span>{code}<span>{mod.STATUS[code]}</span></span></div>"
            f"<div><div><span><span></span>{team}</span><span>무릎</span></div><span>{at}</span></div></button>")


def page(*cards, count=None):
    return (f"<section><header><h2><span>INJURY LIST</span><span>부상자 트래커</span></h2><span>{len(cards) if count is None else count}<!-- --> PLAYERS</span>"
            f"</header><button>전체</button><button>결장</button>{''.join(cards)}</section><section>기사 요약 문장</section>")


def test_only_team_player_status_and_time_are_read():
    rows = mod.parse(page(card("존 김가상", "OUT", "SK"), card("박시험", "Q", "삼성", "1. 2. 09:05"), card("최견본", "RTN", "KT")), "KBL")
    assert rows == [{"team": "서울SK", "player": "존 김가상", "status": "결장", "at": "12.25 14:00"},
                    {"team": "서울삼성", "player": "박시험", "status": "출전 불투명", "at": "01.02 09:05"},
                    {"team": "KT소닉붐", "player": "최견본", "status": "복귀", "at": "12.25 14:00"}]


@pytest.mark.parametrize("html,reason", [
    ("<p>점검 중</p>", "unknown_page"),
    (page(card("김가상", "OUT", "SK"), count=2), "row_count_mismatch"),
    (page(card("김가상", "OUT", "없는팀")), "unknown_row"),
    (page(card("김가상", "OUT", "SK", "방금 전")), "unknown_row"),
])
def test_a_changed_layout_is_an_error_not_an_empty_list(html, reason):
    with pytest.raises(ValueError, match=reason):
        mod.parse(html, "KBL")


def test_changes_are_recorded_once_and_a_failed_league_keeps_its_last_reading(tmp_path, monkeypatch):
    db, clock, pages, calls = RuntimeDatabase(tmp_path / "p.sqlite3"), [NOW], {}, []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None): return clock[0]
    monkeypatch.setattr(mod, "datetime", Clock)
    monkeypatch.setattr(mod.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(mod, "fetch", lambda session, url: calls.append(url) or pages.get(url.rsplit("/", 1)[1], page()))
    pages["kbl"] = page(card("김가상", "OUT", "SK"), card("박시험", "Q", "SK"))
    assert mod.collect(db, object()) == {"written": 2, "read": 4, "errors": {}}
    clock[0] += timedelta(minutes=15)
    assert mod.collect(db, object())["read"] == 0 and len(calls) == 4
    clock[0] += timedelta(minutes=15)
    pages["kbl"] = page(card("김가상", "RTN", "SK"))
    pages["wkbl"] = "<p>점검 중</p>"
    assert mod.collect(db, object()) == {"written": 2, "read": 3, "errors": {"WKBL": "unknown_page"}}
    assert [(row["player"], row["previous"], row["status"]) for row in db.iter_events(mod.STREAM)][2:] == [
        ("김가상", "결장", "복귀"), ("박시험", "출전 불투명", "목록에서 빠짐")]
    leagues = db.get_document(mod.CURRENT)["leagues"]
    assert leagues["WKBL"]["observed_at"] == NOW.isoformat() and len(leagues["KBL"]["rows"]) == 1


def test_the_tracker_overrules_articles_and_expires():
    rows = [{"team": "서울SK", "player": "존 김가상", "status": "결장", "at": "12.25 14:00"},
            {"team": "서울SK", "player": "이복귀", "status": "복귀", "at": "12.25 14:00"},
            {"team": "창원LG", "player": "최견본", "status": "결장", "at": "12.25 14:00"}]
    current = {"leagues": {"KBL": {"observed_at": NOW.isoformat(), "rows": rows}}}
    news = [{"league": "KBL", "team": "서울SK", "player": name, "publisher": "루키", "source_url": "https://www.rookie.co.kr/a",
             "published_at": (NOW - timedelta(hours=1)).isoformat()} for name in ("김가상", "이복귀", "정기사")]

    def shown(now):
        document = {"live": [dict(GAME)]}
        absence_news.attach(document, news, current, now)
        return [(row["player"], row["publisher"]) for row in document["live"][0]["absences"]]
    assert shown(NOW) == [("존 김가상", "K-lineup"), ("정기사", "루키")]
    current["leagues"]["KBL"]["observed_at"] = (NOW - timedelta(hours=7)).isoformat()
    assert [publisher for _, publisher in shown(NOW)] == ["루키"] * 3
