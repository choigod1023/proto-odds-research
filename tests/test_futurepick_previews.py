import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import futurepick_previews as mod
from runtime_db import RuntimeDatabase

URL = "https://future-pick.com/originals/kovo-1008-vs-1001-20261225"
AT = "2026-12-25T01:00:00+00:00"
GAME = {"sport": "vl", "league": "KOVO남", "home": "OK저축", "away": "대한항공", "year": 2026, "date": "12.25(금) 14:00"}
OTHER = dict(GAME, home="우리카드", away="삼성화재")
PICKS = "픽 대한항공 -1.5 배당 1.83 시그널 A 무료 공개 픽 언더 183.5 배당 1.83 시그널 A"


def page(picks=PICKS, published="2026-12-24T23:05:00.123456+00:00", modified=None, clock="14:00"):
    return (f'<title>OK저축은행 vs 대한항공 프리뷰 · 12월 25일 | 부산의 듀스</title>'
            f'<meta property="article:published_time" content="{published}">'
            f'<meta property="article:modified_time" content="{modified or published}">'
            f'<main>V-리그 남자부 2026년 12월 25일 (금) {clock} KST <p>본문 이야기</p> {picks}</main>')


def test_picks_are_read_from_the_home_side_and_no_text_is_kept():
    rows = mod.parse(URL, page(), AT, [OTHER, GAME])
    assert [(r["market"], r["selection"], r["line"], r["posted_odds"]) for r in rows] == [
        ("핸디캡", "핸디원정", 1.5, 1.83), ("언더오버", "언더", 183.5, 1.83)]
    assert not any("본문" in str(value) for row in rows for value in row.values())
    win = mod.parse(URL, page("픽 OK저축은행 승리 배당 2.35 시그널 A"), AT, [GAME])[0]
    assert (win["selection"], win["line"]) == ("홈", None)


@pytest.mark.parametrize("kwargs,at,fixtures,reason", [
    ({"picks": "픽 잠금 50코인"}, AT, [GAME], "no_stated_pick"),
    ({"picks": "픽 언더 183.5 배당 1.83 시그널 A 픽 오버 183.5 배당 1.83 시그널 A"}, AT, [GAME], "no_stated_pick"),
    ({}, "2026-12-25T05:30:00+00:00", [GAME], "outside_pregame_window"),
    ({"modified": "2026-12-25T06:00:00+00:00"}, AT, [GAME], "outside_pregame_window"),
    ({}, AT, [OTHER], "unmatched"),
    ({"clock": "19:00"}, AT, [GAME], "unmatched"),
])
def test_locked_opposed_late_or_unmatched_posts_are_rejected(kwargs, at, fixtures, reason):
    with pytest.raises(ValueError, match=reason):
        mod.parse(URL, page(**kwargs), at, fixtures)


def test_only_domestic_posts_dated_today_or_tomorrow_are_opened():
    xml = "".join(f"<loc>{mod.HOST}/originals/{slug}</loc>" for slug in (
        "kovo-1008-vs-1001-20261225", "kbl-16-vs-70-20261226-column", "wkbl-03-vs-07-20261224", "nba-1-vs-2-20261225"))
    now = mod.datetime.fromisoformat(AT)
    assert [url.rsplit("/", 1)[1] for url in mod.links(xml, now)] == ["kovo-1008-vs-1001-20261225", "kbl-16-vs-70-20261226-column"]


def test_collect_reads_each_post_once_and_attach_lists_the_picks(tmp_path, monkeypatch):
    class Clock(mod.datetime):
        @classmethod
        def now(cls, tz=None): return cls.fromisoformat(AT)
    monkeypatch.setattr(mod, "datetime", Clock)
    db, calls = RuntimeDatabase(tmp_path / "p.sqlite3"), []
    monkeypatch.setattr(mod, "fetch_sitemap", lambda session: f"<loc>{URL}</loc>")
    monkeypatch.setattr(mod, "fetch", lambda session, url: calls.append(url) or page())
    assert mod.collect(db, object(), [GAME]) == {"written": 2, "rejected": {}, "errors": {}}
    assert mod.collect(db, object(), [GAME])["written"] == 0 and calls == [URL]
    rows, document = list(db.iter_events(mod.STREAM)), {"live": [dict(GAME), dict(OTHER)]}
    assert mod.attach(document, rows) == 1 and mod.attach(document, rows) == 0
    assert document["live"][0]["outside_picks"]["picks"] == ["대한항공 -1.5", "언더 183.5"]
    assert "outside_picks" not in document["live"][1]


def test_a_failed_sitemap_is_reported_without_raising(tmp_path, monkeypatch):
    def broken(session): raise ValueError("not_xml_200")
    monkeypatch.setattr(mod, "fetch_sitemap", broken)
    assert mod.collect(RuntimeDatabase(tmp_path / "p.sqlite3"), object(), [GAME])["errors"] == {"sitemap": "ValueError"}


def test_picks_never_reach_the_recommendation_electorate():
    from fixed_tipster_hybrid import context
    rows = mod.parse(URL, page(), AT, [GAME])
    assert context(GAME, rows, "2026-12-25T02:00:00+00:00", "2026-12-25T02:00:00+00:00")["authors"] == 0


def test_agreement_with_the_frozen_pick_is_kept_before_kickoff_and_graded(tmp_path):
    from ai_decision import event_id
    db, now = RuntimeDatabase(tmp_path / "a.sqlite3"), mod.datetime.fromisoformat(AT)
    side = {"market": "언더오버", "selection": "언더", "line": 183.5}
    game = {**GAME, "outside_picks": {"sides": [side]}}
    def records(selection, line=183.5, kickoff=now + mod.timedelta(hours=1), result=None):
        return {event_id(game): {"pick": {"market": "언더오버", "selection": selection, "line": line}, "result": result,
                                 "prediction_snapshot_id": "s1", "kickoff": kickoff.isoformat()}}
    document = {"live": [game]}
    mod.track_agreement(db, document, records("언더", kickoff=now), now)
    mod.track_agreement(db, document, records("언더", line=180.5), now)
    assert document["tipster_agreement_performance"]["agree"]["captured"] == 0
    assert mod.track_agreement(db, document, records("언더"), now) == 1
    assert mod.track_agreement(db, document, records("언더"), now) == 0
    settled = records("언더", result={"result": "hit", "net_units": "0.8"})
    later = {"live": []}
    mod.track_agreement(db, later, settled, now + mod.timedelta(days=1))
    summary = later["tipster_agreement_performance"]
    assert (summary["agree"]["hits"], summary["agree"]["settled"], summary["oppose"]["captured"]) == (1, 1, 0)
    assert mod.agreement([side], {"market": "언더오버", "selection": "오버", "line": 183.5}) == "oppose"
    assert mod.agreement([{**side, "selection": "언더"}, {**side, "selection": "오버"}], {"market": "언더오버", "selection": "언더", "line": 183.5}) is None
