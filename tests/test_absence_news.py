import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import absence_news as mod
from runtime_db import RuntimeDatabase

URL = "https://www.rookie.co.kr/news/articleView.html?idxno=1"
AT = "2026-12-25T06:00:00+00:00"
GAME = {"sport": "bk", "league": "KBL", "home": "서울SK", "away": "서울삼성", "year": 2026, "date": "12.25(금) 16:30"}
LEAD = "서울 SK 나이츠는 25일 잠실에서 열리는 2026-2027 KCC 프로농구 서울 삼성 썬더스와의 경기에서 승리를 노린다. "


def page(body, published="2026-12-25T14:00:00+09:00"):
    return (f'<meta property="article:published_time" content="{published}">'
            f'<div id="article-view-content-div"><p>[루키 = 잠실, 홍길동 기자] {body}</p></div>')


@pytest.mark.parametrize("body,expected", [
    (LEAD + "센터 김가상이 허리 부상으로 결장한다.", [("서울SK", "김가상")]),
    (LEAD + "김가상과 박시험이 감기 증세로 오늘 나서지 못한다.", [("서울SK", "김가상"), ("서울SK", "박시험")]),
    (LEAD + "상대인 삼성은 이날 최견본이 부상으로 결장한다.", [("서울삼성", "최견본")]),
    (LEAD + '감독은 "(김)가상이가 무릎이 아파서 빠지게 됐다"고 말했다.', [("서울SK", "김가상")]),
    (LEAD + "관리 차원에서의 결장이다.", []),
    (LEAD + "SK는 최근 3연패에 빠졌다.", []),
    (LEAD + "부상으로 결장했던 김가상이 이날 복귀한다.", []),
    (LEAD + "SK와 삼성 모두 박시험이 결장한다.", []),
    ("서울 SK 나이츠가 25일 KCC 프로농구 경기에서 이겼다. 김가상이 부상으로 결장했다.", []),
    ("야구 소식이다. 김가상이 부상으로 결장한다.", []),
])
def test_only_a_player_with_one_certain_team_is_kept(body, expected):
    assert [(row["team"], row["player"]) for row in mod.parse(URL, "루키", page(body), AT)] == expected


def test_no_article_text_is_kept_and_a_future_article_is_refused():
    body = LEAD + "센터 김가상이 허리 부상으로 결장한다."
    event, = mod.parse(URL, "루키", page(body), AT)
    assert not any("허리" in str(value) for value in event.values())
    assert event["published_at"] < event["observed_at"]
    with pytest.raises(ValueError, match="future_article"):
        mod.parse(URL, "루키", page(body, "2026-12-25T16:00:00+09:00"), AT)


def test_volleyball_league_needs_two_of_its_clubs():
    text = "프로배구 V-리그에서 우리카드가 삼성화재에 졌다. 우리카드는 세터 김가상이 부상으로 빠졌다."
    assert mod.absences(text) == [("KOVO남", "우리카드", "김가상")]


def test_each_article_is_read_once_and_one_broken_feed_does_not_stop_the_other(tmp_path, monkeypatch):
    db, calls = RuntimeDatabase(tmp_path / "p.sqlite3"), []

    def feed(session, url):
        if "stnsports" in url:
            raise ValueError("not_xml_200")
        return [URL]
    monkeypatch.setattr(mod, "read_feed", feed)
    monkeypatch.setattr(mod.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(mod, "fetch", lambda session, url: calls.append(url) or page(LEAD + "김가상이 부상으로 결장한다.", "2026-12-20T14:00:00+09:00"))
    first = mod.collect(db, object())
    assert (first["written"], first["read"], first["errors"]) == (1, 1, {"STN": "ValueError"})
    assert mod.collect(db, object())["written"] == 0 and calls == [URL]


def test_a_report_marks_only_that_teams_match_within_three_days():
    rows = mod.parse(URL, "루키", page(LEAD + "김가상이 부상으로 결장한다."), AT)
    late, other = dict(GAME, date="12.29(화) 19:00"), dict(GAME, home="창원LG", away="한국가스")
    past = dict(GAME, date="12.25(금) 13:00")
    document = {"live": [dict(GAME), late, other, past]}
    assert mod.attach(document, rows) == 1 and mod.attach(document, rows) == 0
    assert document["live"][0]["absences"] == [{"team": "서울SK", "player": "김가상", "publisher": "루키", "status": "결장", "url": URL, "at": "12.25 14:00"}]
    assert not any("absences" in game for game in document["live"][1:])
    assert mod.attach(document, []) == 1 and document["live"][0]["absences"] == []
