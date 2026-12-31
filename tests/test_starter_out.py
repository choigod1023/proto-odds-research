import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import starter_out as mod
from game_pick import attach, choose
from runtime_db import RuntimeDatabase
from tests.test_game_pick import rows

NOW = datetime(2026, 12, 25, 3, tzinfo=timezone.utc)  # 12:00 KST
GAME = {"sport": "bk", "league": "KBL", "home": "서울SK", "away": "서울삼성", "year": 2026, "date": "12.25(금) 16:30"}


def player(name, team="samsung", status="OUT", games=20, minutes="30:15", note="발목을 다쳤다.", at="2026-12-24T09:00:00+00:00"):
    return {"id": "1", "name": name, "teamId": team, "record": games and {"경기": games, "득점": "9.9", "출전시간": minutes}, "status": status,
            "injury": None if status == "ACTIVE" else {"status": status, "description": note, "updatedAt": at}, "note": "기사 요약 문장"}


def page(*players):
    text = '1:["$","$L27",null,{"league":"kbl","players":' + json.dumps(list(players), ensure_ascii=False) + "}]"
    cut = len(text) // 2  # The site streams its data in several string chunks.
    return "".join(f"<script>self.__next_f.push([1,{json.dumps(part, ensure_ascii=False)}])</script>" for part in (text[:cut], text[cut:]))


def roster(*rows, league="KBL", at=NOW):
    return {"leagues": {league: {"observed_at": at.isoformat(), "rows": list(rows)}}}


def out(name="김가상", team="서울삼성", minutes=30.25, missed=False, at="2026-12-24T09:00:00+00:00"):
    return {"team": team, "player": name, "minutes": minutes, "missed": missed, "at": at}


def test_only_missing_regulars_are_kept_and_no_article_text():
    found = mod.parse(page(player("김가상"), player("박시험", status="ACTIVE"), player("최견본", minutes="24:59"), player("이모형", games=4),
                           player("정표본", status="QUESTIONABLE"), player("한예시", games=None)), "KBL")
    assert found == [out()]


@pytest.mark.parametrize("note", ["27일 경기에 결장했다.", "발목 부상. · 12월 27일 경기까지 결장 (공식 경기 기록)", "재활로 결장 중이다.", "결장이 길어지고 있다.",
                                  "독감으로 엔트리에서 제외되어 쉬었다.", "최근 3경기 연속 결장", "직전 경기에서 출전하지 않았다.", "28일 경기에 나서지 못했다.", "손가락 부상으로 26일 한국전력전 결장. 경과를 본다."])
def test_a_player_who_already_missed_a_game_is_marked(note):
    assert mod.parse(page(player("김가상", note=note)), "KBL")[0]["missed"] is True


@pytest.mark.parametrize("note", ["발목 부상으로 31일 한국전력전 결장이 확정됐다.", "31일 한국전력전 결장 예정이다.", "22일 경기 중 다쳐 2주 진단을 받았다."])
def test_news_of_a_game_still_to_come_is_not_a_missed_game(note):
    assert mod.parse(page(player("김가상", note=note)), "KBL")[0]["missed"] is False


def test_volleyball_keeps_main_scorers_by_points_per_set():
    def scorer(name, points, sets=40):
        return dict(player(name, team="hdec"), record={"경기": 12, "세트": sets, "득점": points})
    assert mod.parse(page(scorer("김가상", 180), scorer("박시험", 119), scorer("최견본", 0, 0)), "KOVO여") == [
        {"team": "현대건설", "player": "김가상", "set_points": 4.5, "missed": False, "at": "2026-12-24T09:00:00+00:00"}]


@pytest.mark.parametrize("html", ["<p>점검 중</p>", page(), page(player("김가상", team="unknown"))])
def test_a_changed_layout_is_an_error(html):
    with pytest.raises(ValueError):
        mod.parse(html, "KBL")


def test_every_team_code_maps_to_a_slip_name():
    from korean_team_names import TEAMS
    assert {league: set(codes.values()) for league, codes in mod.CODES.items()} == {league: set(TEAMS[league]) for league in TEAMS}


def test_the_side_facing_a_first_absence_is_favoured():
    assert mod.signal(roster(out()), GAME, [GAME], NOW) == {"favours": "home", "out": [{"team": "서울삼성", "player": "김가상", "minutes": 30.25}]}
    assert mod.signal(roster(out(team="서울SK")), GAME, [GAME], NOW)["favours"] == "away"


@pytest.mark.parametrize("current,games,now", [
    (None, [], NOW),
    (roster(out(missed=True)), [], NOW),
    (roster(out(), out("박시험", team="서울SK")), [], NOW),  # one each
    (roster(out(), at=NOW - timedelta(hours=7)), [], NOW),  # stale reading
    (roster(out(at="2026-12-20T09:00:00+00:00")), [], NOW),  # too old to be a first absence
    (roster(out()), [dict(GAME, home="원주DB", away="서울삼성", date="12.24(목) 19:00")], NOW),  # reported before their previous game
    (roster(out()), [dict(GAME, home="원주DB", away="서울삼성", date="12.25(금) 14:00")], NOW),  # another game comes first
    (roster(out()), [], NOW - timedelta(days=4)),
    (roster(out()), [], NOW + timedelta(hours=5)),  # started
])
def test_no_signal_unless_it_is_the_first_game_missed(current, games, now):
    assert mod.signal(current, GAME, [GAME, *games], now) is None


def test_a_report_after_the_previous_game_still_counts():
    before = dict(GAME, home="원주DB", away="서울삼성", date="12.23(수) 19:00")
    assert mod.signal(roster(out()), GAME, [before, GAME], NOW)["favours"] == "home"


def test_attach_sets_clears_and_leaves_started_games_alone():
    doc = {"live": [dict(GAME)], "past": []}
    assert mod.attach(doc, roster(out()), NOW) == 1 and mod.attach(doc, roster(out()), NOW) == 0
    assert doc["live"][0]["starter_out"]["favours"] == "home"
    assert mod.attach(doc, roster(), NOW + timedelta(hours=5)) == 0 and doc["live"][0]["starter_out"]
    assert mod.attach(doc, roster(), NOW) == 1 and "starter_out" not in doc["live"][0]


def test_collect_reads_hourly_and_keeps_the_last_good_reading(tmp_path, monkeypatch):
    db, clock, pages, calls = RuntimeDatabase(tmp_path / "p.sqlite3"), [NOW], {}, []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None): return clock[0]
    monkeypatch.setattr(mod, "datetime", Clock)
    monkeypatch.setattr(mod.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(mod, "fetch", lambda session, url: calls.append(url) or pages[url])
    empty = {"https://klineup.com/vleague-m/players": ("kepco", "박시험"), "https://klineup.com/vleague-w/players": ("ibk", "박시험")}
    pages.update({url: page(player(name, team=team, status="ACTIVE")) for url, (team, name) in empty.items()})
    pages.update({"https://klineup.com/kbl/players": page(player("김가상")), "https://klineup.com/wkbl/players": page(player("박시험", team="kb", status="ACTIVE"))})
    assert mod.collect(db, object()) == {"read": 4, "errors": {}}
    assert "기사 요약" not in json.dumps(db.get_document(mod.CURRENT), ensure_ascii=False) and "다쳤다" not in json.dumps(db.get_document(mod.CURRENT), ensure_ascii=False)
    clock[0] += timedelta(minutes=15)
    assert mod.collect(db, object())["read"] == 0 and len(calls) == 4
    clock[0] += timedelta(hours=1)
    pages["https://klineup.com/kbl/players"] = "<p>점검 중</p>"
    result = mod.collect(db, object())
    assert result["read"] == 3 and list(result["errors"]) == ["KBL"]
    assert db.get_document(mod.CURRENT)["leagues"]["KBL"]["rows"] == [dict(out(), since=NOW.isoformat())]  # the first sighting stays


WINNER = rows("1", "승패", "", None, ("홈", "원정"), (1.4, 2.3))
TOTAL = rows("3", "언더오버", "U 160.5", 160.5, ("언더", "오버"), (1.3, 2.6), "full:total_half")


def pick(favours, options=(*WINNER, *TOTAL), sport="bk"):
    return choose({"sport": sport, "options": list(options), **({"starter_out": {"favours": favours, "out": []}} if favours else {})})


def test_the_favoured_side_beats_a_likelier_total():
    assert (pick(None)["market"], pick(None).get("starter_out")) == ("언더오버", None)
    chosen = pick("home")
    assert (chosen["market"], chosen["selection"], chosen["starter_out"]) == ("승패", "홈", "with")
    assert chosen["probability"] == pytest.approx(2.3 / 3.7, abs=1e-9)  # The chance shown stays the one in the price.
    assert (chosen["replaced"]["market"], chosen["replaced"]["selection"], chosen["replaced"]["odds"]) == ("언더오버", "언더", 1.3)


def test_the_pick_is_never_flipped_to_the_underdog():
    assert (pick("away")["market"], pick("away").get("starter_out")) == ("언더오버", None)
    against = pick("away", WINNER)
    assert (against["selection"], against["starter_out"]) == ("홈", "against") and "replaced" not in against
    assert "replaced" not in pick("home", WINNER) and pick("home", WINNER)["starter_out"] == "with"


def test_volleyball_marks_the_pick_without_choosing_another_market():
    assert (pick("home", sport="vl")["market"], pick("home", sport="vl").get("starter_out")) == ("언더오버", None)
    assert [pick(side, WINNER, "vl")["starter_out"] for side in ("home", "away")] == ["with", "against"]


def test_these_picks_are_also_counted_apart():
    def record(tag, result):
        return {"pick": {"version": "all-market-pick-v2", "probability": .6, **({"starter_out": tag} if tag else {})}, "league": "KBL",
                "result": {"result": result, "net_units": "0.4" if result == "hit" else "-1"}}
    document = {}
    attach(document, {"a": record("with", "hit"), "b": record("against", "miss"), "c": record(None, "hit")})
    summary = document["game_pick_performance"]
    assert summary["settled"] == 3
    assert [(summary["starter_out"][key]["hits"], summary["starter_out"][key]["decided"]) for key in ("with", "against")] == [(1, 1), (0, 1)]
    assert sum(row["hits"] for row in summary["starter_out"]["leagues"].values()) == 1


def test_a_player_seen_out_before_the_last_game_is_not_a_first_absence():
    """Notes are refreshed after a missed game, so the first sighting decides."""
    start = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
    game = {"year": 2026, "league": "KBL", "sport": "bk", "home": "서울SK", "away": "서울삼성", "date": "12.25(금) 19:00"}
    last = dict(game, away="창원LG", date="12.23(수) 19:00")
    now = start - timedelta(hours=5)
    row = {"team": "서울삼성", "player": "김가상", "minutes": 30.0, "missed": False, "at": (start - timedelta(hours=20)).isoformat()}
    last["home"] = "서울삼성"
    current = lambda since: {"leagues": {"KBL": {"observed_at": now.isoformat(), "rows": [dict(row, since=since.isoformat())]}}}
    assert mod.signal(current(start - timedelta(hours=20)), game, [game, last], now)["favours"] == "home"
    assert mod.signal(current(start - timedelta(days=3)), game, [game, last], now) is None
