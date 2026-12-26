from datetime import datetime
from zoneinfo import ZoneInfo

from src import today_combo


NOW = datetime(2026, 9, 5, 10, tzinfo=ZoneInfo("Asia/Seoul"))


def feed(**changes):
    row = {"home": "LG", "away": "삼성", "date": "09.05(토) 18:00",
           "league": "KBO", "sport": "bs", "market": "승패",
           "label": "", "odds": [1.55, 2.3], "result": "경기전", **changes}
    return {"generated_at": "2026-09-05T09:55:00+09:00",
            "markets": {"105": {"10": row}},
            # Intentionally inconsistent legacy price map: metadata is canonical.
            "odds": {"105": {"10": [2.3, 1.55]}}}


def loader(monkeypatch, live, picks=None, grades=None):
    values = {"live_odds": live, "picks_v2": picks or {},
              "loss_grades": grades or {"odds_bins": []},
              "today": {"generated_at": "2026-09-02T01:00:00Z", "rounds": []}}
    calls = []

    def load(name, path):
        calls.append(name)
        return values.get(name)

    monkeypatch.setattr(today_combo, "load_runtime_artifact", load)
    return calls


def test_new_round_candidates_do_not_depend_on_stale_today(monkeypatch):
    calls = loader(monkeypatch, feed())
    source = today_combo._candidate_source()
    candidates = today_combo.legs_today(NOW, source=source)
    assert len(candidates) == 1
    assert candidates[0]["round"] == 105
    assert candidates[0]["sel"] == "홈"
    assert candidates[0]["odds"] == 1.55
    assert candidates[0]["price_source"] == "live_odds"
    assert source["generated_at"] == "2026-09-05T09:55:00+09:00"
    assert "today" not in calls


def test_changed_line_and_prices_are_taken_from_one_snapshot(monkeypatch):
    loader(monkeypatch, feed(market="언더오버", label="U 9.5", odds=[1.6, 2.2]))
    candidates = today_combo.legs_today(NOW)
    assert candidates[0]["market_label"] == "U 9.5"
    assert candidates[0]["sel"] == "언더"
    assert candidates[0]["odds"] == 1.6


def test_terminal_and_empty_live_markets_do_not_resurrect_old_candidates(monkeypatch):
    for result in ("홈승", "취소", "연기", "중단"):
        loader(monkeypatch, feed(result=result))
        assert today_combo.legs_today(NOW) == []
    loader(monkeypatch, {"markets": {}}, {"live": [{"status": "경기전"}]})
    assert today_combo._candidate_source()["rounds"] == []


def test_picks_fallback_preserves_selection_order_and_excludes_finished(monkeypatch):
    game = {"home": "LG", "away": "삼성", "date": "09.05(토) 18:00",
            "league": "KBO", "sport": "bs", "round": 105, "status": "경기전",
            "options": [{"게임번호": "10", "market": "승패", "선택": "원정", "배당": 2.3},
                        {"게임번호": "10", "market": "승패", "선택": "홈", "배당": 1.55}]}
    loader(monkeypatch, {}, {"generated_at": "2026-09-05T09:55:00+09:00", "live": [game]})
    source = today_combo._candidate_source()
    assert source["candidate_source"] == "picks_v2"
    assert today_combo.legs_today(NOW, source=source)[0]["sel"] == "홈"
    game["status"] = "정산"
    assert today_combo.legs_today(NOW) == []


def test_build_reports_actual_source_time(monkeypatch):
    calls = loader(monkeypatch, feed())
    monkeypatch.setattr(today_combo, "live_snapshot", lambda *args: {})
    monkeypatch.setattr(today_combo, "load_artifact", lambda *args: None)
    payload = today_combo.build()
    assert payload["source_generated_at"] == "2026-09-05T09:55:00+09:00"
    assert payload["candidate_source"] == "live_odds"
    assert "today" not in calls


GRADES = {
    "market_bins": [{"fam": "승무패", "bin": "1.0-1.3", "roi": -0.065}],
    "odds_bins": [{"bin": "1.0-1.3", "roi": -0.09},
                  {"bin": "1.3-1.5", "roi": -0.10},
                  {"bin": "1.5-1.8", "roi": -0.11},
                  {"bin": "3.0-5.0", "roi": -0.25},
                  {"bin": "5.0+", "roi": -0.30}],
}


def test_loss_choice_prioritizes_confirmed_single_before_two_lower_prices(monkeypatch):
    live = feed(odds=[1.5, 2.3], 한경기구매=True)
    markets = live["markets"]["105"]
    markets["11"] = dict(markets["10"], home="NC", odds=[1.25, 3.5], 한경기구매=False)
    markets["12"] = dict(markets["11"], home="KT")
    loader(monkeypatch, live, grades=GRADES)
    monkeypatch.setattr(today_combo, "load_artifact", lambda *args: None)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(today_combo, "datetime", Clock)
    payload = today_combo.build()
    assert len(payload["candidates"]) == 3
    assert all(c["recommendation_status"] == "pass" for c in payload["candidates"])
    assert today_combo.pick_legs(payload["candidates"], ["1.0-1.3", "1.0-1.3"]) is None
    assert payload["plans"] == [] and payload["solo"] is None
    assert payload["loss_choice"]["legs"] == 1
    assert payload["loss_choice"]["picks"][0]["game_no"] == "10"
    assert payload["loss_choice"]["historical_expected_roi"] == -0.10
    del markets["10"]["한경기구매"]
    choice = today_combo.build()["loss_choice"]
    assert choice["legs"] == 2
    assert {c["game_no"] for c in choice["picks"]} == {"11", "12"}
    assert choice["historical_expected_roi"] == -0.1719


def test_loss_choice_prefers_market_band_and_requires_distinct_games_in_one_round(monkeypatch):
    live = feed(market="승무패", odds=[1.30, 4.5, 7.5])
    loader(monkeypatch, live)
    offers = today_combo.legs_today(NOW, research=True)
    fav = next(c for c in offers if c["is_market_favorite"])
    assert today_combo.loss_choice(offers, GRADES) is None
    assert today_combo.loss_choice([fav, dict(fav, game_no=11)], GRADES) is None
    other = dict(fav, event_key="다른 경기", game_no=11, round=106)
    assert today_combo.loss_choice([fav, other], GRADES) is None
    single = dict(fav, single_eligible=True)
    other_single = dict(single, market="승패", n_way=2, odds=1.2)
    choice = today_combo.loss_choice([other_single, single], GRADES)
    assert choice["actual_odds"] == 1.30
    assert choice["historical_expected_roi"] == -0.065
    assert today_combo.loss_choice([single], {}) is None
    for price in (5, 5.01):
        assert today_combo.loss_choice([dict(single, odds=price)], GRADES) is None
    for changes in ({"market": "핸디캡"}, {"is_market_favorite": False}, {"market_gap": 0}):
        assert today_combo.loss_choice([dict(single, **changes)], GRADES) is None


def test_basketball_choice_shows_the_same_probability_as_the_game_pick(monkeypatch):
    loader(monkeypatch, feed(odds=[1.2, 3.2], 한경기구매=True, sport="bk", league="WKBL"))
    offers = today_combo.legs_today(NOW, research=True)
    assert today_combo.hit_choice(offers, GRADES)["market_hit_prob"] == round(3.2 / 4.4, 4)


def test_hit_choice_uses_every_market_and_ranks_by_probability(monkeypatch):
    loader(monkeypatch, feed(odds=[1.25, 3.4], 한경기구매=True))
    base = next(c for c in today_combo.legs_today(NOW, research=True) if c["is_market_favorite"])
    draw = dict(base, market="승무패", n_way=3, market_prob=0.75)
    # 3방향 핸디캡은 손실 최소에서는 빠지지만 적중 우선에서는 비교한다.
    line = dict(base, market="핸디캡", n_way=3, market_prob=0.85, odds=1.1, game_no="11")
    assert today_combo.loss_choice([draw, line], GRADES)["picks"][0]["market"] == "승무패"
    hit = today_combo.hit_choice([draw, line], GRADES)
    assert hit["legs"] == 1 and hit["picks"][0]["market"] == "핸디캡"
    assert hit["market_hit_prob"] == 0.85
    pair = [dict(draw, single_eligible=False),
            dict(line, single_eligible=False, event_key="다른 경기")]
    assert today_combo.hit_choice(pair, GRADES)["market_hit_prob"] == round(0.75 * 0.85, 4)
    assert today_combo.hit_choice([dict(line, is_market_favorite=False)], GRADES) is None
    assert today_combo.hit_choice([line], {}) is None


def test_market_candidates_survive_vote_policy_filter(monkeypatch):
    from src.fixed_tipster_hybrid import VERSION
    live = feed(odds=[1.5, 2.3])
    markets = live["markets"]["105"]
    markets["11"] = dict(markets["10"], market="핸디캡", label="H -1.5", odds=[1.7, 1.9])
    markets["12"] = dict(markets["10"], market="언더오버", label="U 9.5", odds=[1.4, 2.6])
    markets["13"] = dict(markets["10"], market="홀짝", odds=[1.7, 1.9])
    loader(monkeypatch, live, grades={**GRADES, "odds_bins": GRADES["odds_bins"]})
    monkeypatch.setattr(today_combo, "load_artifact", lambda *args: None)
    monkeypatch.setattr(today_combo, "live_snapshot", lambda *args: {})

    def vote(candidates):
        for c in candidates:
            c.update(reason="", selection_policy=VERSION,
                     selection_policy_applied=c["market"] == "승패" and c["sel"] == "홈")
        return candidates

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(today_combo, "_enrich_candidates", vote)
    monkeypatch.setattr(today_combo, "datetime", Clock)
    payload = today_combo.build()
    assert {c["market"] for c in payload["candidates"]} == {"승패"}  # 투표 원장은 그대로다.
    rows = payload["market_candidates"]
    assert [c["market"] for c in rows] == ["언더오버", "승패", "핸디캡"]
    assert [c["market_prob"] for c in rows] == sorted((c["market_prob"] for c in rows), reverse=True)


def _offer(no, market, odds, prob, **changes):
    return {"event_key": f"e{no}", "round": 1, "game_no": str(no), "market": market, "odds": odds,
            "n_way": 2, "market_prob": prob, "market_gap": 0.1, "is_market_favorite": True,
            "single_eligible": False, **changes}


def test_each_market_and_challenge_is_selected_despite_low_priced_winners():
    winners = [_offer(no, "승패", 1.2, 0.8, single_eligible=True) for no in (1, 2)]
    lines = [_offer(1, "핸디캡", 1.7, 0.55, single_eligible=True), _offer(2, "핸디캡", 1.4, 0.65, single_eligible=True),
             _offer(1, "언더오버", 1.75, 0.53), _offer(2, "언더오버", 1.8, 0.51)]
    offers = winners + lines
    assert today_combo.hit_choice(offers, GRADES)["picks"][0]["market"] == "승패"
    handicap = today_combo.market_choice(offers, GRADES, "핸디캡")
    assert (handicap["legs"], handicap["picks"][0]["odds"]) == (1, 1.7)
    totals = today_combo.market_choice(offers, GRADES, "언더오버")
    assert totals["legs"] == 2 and {p["market"] for p in totals["picks"]} == {"언더오버"}
    assert today_combo.market_choice([dict(lines[2])], GRADES, "언더오버") is None


def test_challenge_matches_exhaustive_search_and_never_pairs_one_game():
    import itertools, random
    rng = random.Random(7)
    for _ in range(60):
        offers = []
        for no in range(rng.randint(1, 14)):
            odds = round(rng.uniform(1.05, 3.2), 2)
            offers.append(_offer(no % 6, rng.choice(["승패", "핸디캡", "언더오버"]), odds, round(0.9 / odds, 4),
                                 round=rng.choice([1, 2]), game_no=str(no)))
        valid = [a["market_prob"] * b["market_prob"] for a, b in itertools.combinations(today_combo._with_history(offers, GRADES), 2)
                 if a["round"] == b["round"] and a["event_key"] != b["event_key"]
                 and 2.5 <= a["odds"] * b["odds"] < 5]
        choice = today_combo.challenge_choice(offers, GRADES)
        assert (choice is None) == (not valid)
        if choice:
            assert choice["market_hit_prob"] == round(max(valid), 4)
            assert len({p["event_key"] for p in choice["picks"]}) == 2


def test_empty_choices_explain_why():
    def reasons(offers):
        choices = {"handicap_choice": today_combo.market_choice(offers, GRADES, "핸디캡"),
                   "totals_choice": today_combo.market_choice(offers, GRADES, "언더오버"),
                   "challenge_choice": today_combo.challenge_choice(offers, GRADES)}
        return today_combo.choice_reasons(offers, GRADES, choices)
    empty = reasons([])
    assert set(empty) == {"handicap_choice", "totals_choice", "challenge_choice"}
    assert "없습니다" in empty["handicap_choice"]
    low = reasons([_offer(1, "핸디캡", 1.4, 0.65), _offer(1, "언더오버", 1.8, 0.5, market_gap=0)])
    assert "1.5배 미만" in low["handicap_choice"]
    assert "확률이 같거나" in low["totals_choice"]
    assert "2.5배 이상" in low["challenge_choice"]
    lone = reasons([_offer(1, "핸디캡", 1.7, 0.55)])
    assert "짝도 없습니다" in lone["handicap_choice"]
    full = reasons([_offer(no, market, 1.75, 0.53) for no in (1, 2) for market in ("핸디캡", "언더오버")])
    assert full == {}
