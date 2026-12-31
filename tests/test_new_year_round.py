from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import live_market_refresh as refresh
import odds_live
from wisetoto import proto_seasons

KST = timezone(timedelta(hours=9))


def _row(number, date, odds, result="경기전"):
    return SimpleNamespace(game_no=number, date_text=date, sport="bk", league="KBL", home="가", away="나",
                           market_family="승패", market_label="", n_way=2, odds=odds, result=result)


def test_seasons_around_new_year():
    assert proto_seasons(datetime(2026, 12, 31, 20, tzinfo=KST)) == [2026, 2027]
    assert proto_seasons(datetime(2027, 1, 1, 0, 30, tzinfo=KST)) == [2027, 2026]
    assert proto_seasons(datetime(2027, 1, 20, tzinfo=KST)) == [2027]
    assert proto_seasons(datetime(2027, 6, 1, tzinfo=KST)) == [2027]


def test_first_round_of_next_year_is_found_while_old_round_closes(monkeypatch):
    sold = {(2026, 155): [_row("0700", "12.31(목) 19:00", [1.5, 2.4], "홈승")],
            (2027, 1): [_row("0710", "12.31(목) 21:30", [1.3, 2.82])]}
    monkeypatch.setattr(odds_live, "get_current_round",
                        lambda year, sess: {2026: (155, "a"), 2027: (1, "b")}[year])
    fetch = lambda year, rnd: sold.get((year, rnd))
    found = odds_live._rounds_around_new_year(None, fetch, [2026, 2027], {"rounds": [155]})
    assert found == {155: 2026, 1: 2027}
    document = odds_live._document(fetch, found)
    assert document["seasons"] == {"1": 2027, "155": 2026}
    # 새해가 된 뒤에도 전년도 회차의 연도를 기억한다.
    assert odds_live._rounds_around_new_year(None, fetch, [2027, 2026], document) == found


def test_kickoff_year_follows_the_round_not_the_clock():
    feed = {"seasons": {"1": 2027, "155": 2026}}
    eve = datetime(2026, 12, 31, 11, tzinfo=timezone.utc)
    later = datetime(2027, 1, 1, 3, tzinfo=timezone.utc)
    kickoff = lambda rnd, now, date: refresh._game_kickoff(
        {"year": refresh._season(feed, rnd, now), "round": rnd, "date": date}, now)
    assert kickoff(1, eve, "12.31(목) 21:30") == datetime(2026, 12, 31, 21, 30)
    assert kickoff(1, eve, "01.01(금) 14:00") == datetime(2027, 1, 1, 14, 0)
    assert kickoff(155, later, "12.31(목) 19:00") == datetime(2026, 12, 31, 19, 0)


def test_next_year_round_becomes_a_pregame_game():
    row = _row("0710", "12.31(목) 21:30", [1.3, 2.82])
    feed = odds_live._document(lambda year, rnd: [row], {1: 2027})
    feed["generated_at"] = "2026-12-31T11:50:00+00:00"
    clock = datetime(2026, 12, 31, 11, 50, tzinfo=timezone.utc)
    document, changed = refresh.refresh_document({"live": [], "past": []}, feed, now=clock)
    game, = document["live"]
    assert changed == 1 and game["status"] == "경기전" and game["year"] == 2027 and game["options"]


def test_full_generator_reads_each_round_from_its_own_year():
    from generate_v2 import _round_years
    published = {"live": [{"round": 155, "year": 2026}], "past": [{"round": 154, "year": 2026}]}
    assert _round_years({"seasons": {"1": 2027}}, published) == {1: 2027, 154: 2026, 155: 2026}
    assert _round_years({}, {}) == {}
