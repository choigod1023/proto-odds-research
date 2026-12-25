import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import newspim_previews as mod
from runtime_db import RuntimeDatabase

URL = "https://www.newspim.com/news/view/20261224000805"
AT = "2026-12-25T01:00:00+00:00"
GAME = {"sport": "bk", "league": "KBL", "home": "서울SK", "away": "서울삼성", "year": 2026, "date": "12.25(금) 16:30"}
OTHER = dict(GAME, home="창원LG", away="한국가스", date="12.25(금) 14:00")


def page(verdict="SK의 근소한 우세를 예상한다", title="25일 KBL 잠실 SK-삼성전, S더비 승자는", published="2026-12-25T09:00:00+09:00"):
    return (f'<title>[AI프리뷰] {title}</title><meta property="article:published_time" content="{published}">'
            f'<section class="contents">삼성의 승리를 예상하는 팬도 있다. ◆종합 전망 흐름을 종합하면 {verdict}.</section>')


def test_only_the_stated_conclusion_is_read_and_no_text_is_kept():
    event = mod.parse(URL, page(), AT, [OTHER, GAME])
    assert event["side"] == "홈" and event["fixture"][2:4] == ["서울SK", "서울삼성"]
    assert mod.parse(URL, page("삼성의 우세가 예상된다"), AT, [GAME])["side"] == "원정"
    assert not any("S더비" in str(value) for value in event.values())


@pytest.mark.parametrize("kwargs,at,fixtures,reason", [
    ({"verdict": "팽팽한 승부가 될 전망이다"}, AT, [GAME], "no_stated_side"),
    ({"verdict": "SK의 우세를 예상한다. 삼성의 승리를 전망한다"}, AT, [GAME], "no_stated_side"),
    ({}, "2026-12-25T07:30:00+00:00", [GAME], "outside_pregame_window"),
    ({}, AT, [OTHER], "unmatched"),
    ({"title": "24일 KBL 잠실 SK-삼성전"}, AT, [GAME], "unmatched"),
])
def test_unclear_late_or_unmatched_articles_are_rejected(kwargs, at, fixtures, reason):
    with pytest.raises(ValueError, match=reason):
        mod.parse(URL, page(**kwargs), at, fixtures)


def test_volleyball_conclusions_and_same_named_clubs():
    match = dict(GAME, sport="vl", league="KOVO여", home="IBK기업", away="현대건설")
    title = "25일 KOVO 화성 IBK기업은행-현대건설전"
    assert mod.parse(URL, page("IBK기업은행의 세트스코어 3-1 승리를 예상한다", title), AT, [match, GAME])["side"] == "홈"


def test_collect_reads_each_article_once_and_attach_marks_the_card(tmp_path, monkeypatch):
    class Clock(mod.datetime):
        @classmethod
        def now(cls, tz=None): return cls.fromisoformat(AT)
    monkeypatch.setattr(mod, "datetime", Clock)
    db, calls = RuntimeDatabase(tmp_path / "p.sqlite3"), []

    def http(session, url):
        calls.append(url)
        if url == mod.LISTS[1]:
            raise ValueError("not_html_200")
        if url == mod.LISTS[0]:
            return ('<a href="/news/view/20261224000805">[AI프리뷰] 25일 KBL 잠실 SK-삼성전</a>'
                    '<a href="/news/view/1">[AI상보] 25일 KBL 경기 결과</a>')
        return page()
    monkeypatch.setattr(mod, "fetch", http)
    assert mod.collect(db, object(), [GAME]) == {"written": 1, "rejected": {}, "errors": {"111070": "ValueError"}}
    assert mod.collect(db, object(), [GAME])["written"] == 0
    assert calls.count(URL) == 1
    rows = list(db.iter_events(mod.STREAM))
    document = {"live": [dict(GAME), dict(OTHER)]}
    assert mod.attach(document, rows) == 1 and mod.attach(document, rows) == 0
    assert document["live"][0]["outside_preview"]["team"] == "서울SK"
    assert "outside_preview" not in document["live"][1]


def test_previews_never_reach_the_recommendation_electorate():
    from fixed_tipster_hybrid import context
    event = mod.parse(URL, page(), AT, [GAME])
    assert context(GAME, [event], "2026-12-25T02:00:00+00:00", "2026-12-25T02:00:00+00:00")["authors"] == 0
