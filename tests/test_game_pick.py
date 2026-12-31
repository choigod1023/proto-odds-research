from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from game_pick import attach, choose
from live_market_refresh import record_live_market_revisions, refresh_document, settle_live_market_results
from prediction_runtime import PredictionRuntime
from tests.test_live_ledger_settlement import feed
from tests.test_live_market_refresh import admissible_votes_for_offer_ledger_regressions

UTC = timezone.utc


def rows(no, market, label, line, names, prices, scope=None):
    extra = dict(period="full_game", settlement_scope=scope) if scope else {}
    return [dict(게임번호=no, market=market, label=label, line=line, n_way=len(names), 선택=name, 배당=price,
                 selection_id=f"s{no}{i}", offer_id=f"o{no}{i}", **extra)
            for i, (name, price) in enumerate(zip(names, prices))]


OPTIONS = [*rows("1", "승패", "", None, ("홈", "원정"), (1.2, 3.2)),
           *rows("2", "핸디캡", "H -5.5", -5.5, ("핸디홈", "핸디원정"), (1.7, 1.78), "full:handicap_half"),
           *rows("3", "언더오버", "U 160.5", 160.5, ("언더", "오버"), (1.76, 1.72), "full:total_half"),
           *rows("4", "홀짝", "", None, ("홀", "짝"), (1.1, 5.0))]


def test_picks_the_likeliest_side_across_markets_in_every_sport():
    for sport in ("bs", "bk", "vl"):
        pick = choose({"sport": sport, "options": OPTIONS})
        assert (pick["market"], pick["selection"], pick["recommendation_status"]) == ("승패", "홈", "pass")
    pick = choose({"sport": "bk", "options": OPTIONS[2:]})
    assert (pick["market"], pick["selection"], pick["settlement_rule"]) in {
        ("핸디캡", "핸디홈", "handicap_half"), ("언더오버", "오버", "total_half")}


def test_probability_uses_shin_except_in_basketball():
    assert choose({"sport": "bk", "options": OPTIONS})["probability"] == pytest.approx(3.2 / 4.4, abs=1e-9)
    # web/src/lib/game-pick.test.mjs pins the same value
    assert choose({"sport": "vl", "options": OPTIONS})["probability"] == 0.760416667


def test_records_of_the_previous_version_stay_graded_but_are_counted_apart():
    def record(version, result):
        return {"pick": {"version": version, "probability": .6}, "result": {"result": result, "net_units": "0.4" if result == "hit" else "-1"}}
    document = {}
    attach(document, {"a": record("all-market-pick-v1", "miss"), "b": record("all-market-pick-v2", "hit")})
    summary = document["game_pick_performance"]
    assert (summary["version"], summary["settled"], summary["hits"]) == ("all-market-pick-v2", 1, 1)
    assert [(row["version"], row["settled"], row["hits"]) for row in summary["earlier"]] == [("all-market-pick-v1", 1, 0)]


def test_results_are_split_by_region_next_to_the_expected_hit_rate():
    def record(league, result, probability):
        return {"pick": {"version": "all-market-pick-v2", "probability": probability}, "league": league,
                "result": result and {"result": result, "net_units": "0.4" if result == "hit" else "-1"}}
    document = {}
    attach(document, {"a": record("KBL", "hit", .6), "b": record("NBA", "miss", .7), "c": record("NBA", "hit", .5),
                      "d": record("NBA", None, .9)})
    home, overseas = (document["game_pick_performance"]["regions"][key] for key in ("home", "overseas"))
    assert (home["hits"], home["decided"], home["expected_hit_rate"]) == (1, 1, .6)
    assert (overseas["hits"], overseas["decided"], overseas["pending"]) == (1, 2, 1)
    assert overseas["expected_hit_rate"] == pytest.approx(.6)


def test_home_leagues_match_the_web_copy():
    import re
    from pathlib import Path
    from game_pick import HOME_LEAGUES
    source = (Path(__file__).parents[1] / "web/src/lib/pair-picks.js").read_text(encoding="utf-8")
    assert set(re.findall(r'"([^"]+)"', source.split("HOME_LEAGUES = new Set([")[1].split("]")[0])) == HOME_LEAGUES


def test_skips_products_it_could_not_settle():
    assert choose({"sport": "sc", "options": rows("5", "언더오버", "U 2.5", 2.5, ("언더", "오버"), (1.5, 2.3))}) is None
    assert choose({"sport": "bk", "options": rows("6", "승패", "", None, ("홈", "원정"), (1.75, 1.75))}) is None
    assert choose({"sport": "bk", "options": OPTIONS[:1]}) is None
    assert choose({"sport": "bk"}) is None


def test_records_before_cutoff_and_settles_apart_from_the_winner_pick(tmp_path):
    odds = feed()
    odds["markets"]["102"]["7101"] = {**odds["markets"]["102"]["7100"], "game_no": "7101", "market": "언더오버",
                                      "label": "U 9.5", "odds": [1.31, 2.9]}
    doc, _ = refresh_document({"live": [], "past": []}, odds)
    game = doc["live"][0]
    for row in game["options"]:
        if row["market"] == "언더오버":
            row.update(period="full_game", settlement_scope="full_including_extra:total_half")
    clock = [datetime(2026, 8, 30, 1, 5, tzinfo=UTC)]
    runtime = PredictionRuntime(tmp_path / "ledger.jsonl", clock=lambda: clock[0])
    record_live_market_revisions(doc, odds["generated_at"], runtime)
    frozen = deepcopy(runtime.records()[0])
    (event, record), = runtime.game_pick_records().items()
    assert (record["pick"]["market"], record["pick"]["odds"], record["result"]) == ("언더오버", 1.31, None)
    assert attach(doc, runtime.game_pick_records()) and not attach(doc, runtime.game_pick_records())
    assert doc["game_pick_performance"]["pending"] == 1 and game["game_pick_record"] == record

    clock[0] = datetime(2026, 8, 30, 14, tzinfo=UTC)
    odds["generated_at"] = "2026-08-30T13:00:00+00:00"
    odds["markets"]["102"]["7100"]["result"] = "홈패"
    odds["markets"]["102"]["7101"]["result"] = "언더"
    assert settle_live_market_results(odds, runtime) == 1
    assert settle_live_market_results(odds, runtime) == 0
    assert runtime.records()[0] == frozen
    assert runtime.ui_records()[event]["result"] == "miss"
    assert runtime.game_pick_records()[event]["result"]["net_units"] == "0.31"
    attach(doc, runtime.game_pick_records())
    assert (doc["game_pick_performance"]["hits"], doc["game_pick_performance"]["settled"]) == (1, 1)


@pytest.fixture
def steady_votes(monkeypatch):
    """The shared fixture re-dates its vote on every refresh, which alone forces a revision."""
    import fixed_tipster_hybrid as policy
    from public_tipster_votes import SOURCE, fixture_key
    context = policy.context

    def seeded(game, rows, as_of, built_at):
        vote = dict(source=SOURCE, event_type="first_observed", eligible_pre_event=True,
                    provenance="live_http_observation", market_type="full_game_winner", fixture=fixture_key(game),
                    side="홈", voter="steady-author", pick_id="steady", observed_at="2026-08-29T01:00:00+00:00",
                    source_url="https://pick79.com/posts/detail/steady/", content_hash="synthetic-steady-evidence")
        return context(game, [vote], as_of, built_at)
    monkeypatch.setattr(policy, "context", seeded)


def recorded_before_the_feature(tmp_path, monkeypatch, clock):
    """A fixture whose ledger record predates game_pick, with an otherwise stable input."""
    import prediction_runtime
    runtime = PredictionRuntime(tmp_path / "ledger.jsonl", clock=lambda: clock[0])
    odds = feed()
    with monkeypatch.context() as old:
        old.setattr(prediction_runtime, "choose_game_pick", lambda game: None)
        doc, _ = refresh_document({"live": [], "past": []}, odds)
        record_live_market_revisions(doc, odds["generated_at"], runtime)
    doc["live"][0].pop("game_pick_version")
    assert doc["live"][0]["prediction_record"]
    assert len(runtime.records()) == 1 and not runtime.game_pick_records()
    return runtime, odds, doc


def test_an_already_recorded_fixture_gets_its_pick_once_without_a_price_change(tmp_path, monkeypatch, steady_votes):
    clock = [datetime(2026, 8, 30, 1, 5, tzinfo=UTC)]
    runtime, odds, doc = recorded_before_the_feature(tmp_path, monkeypatch, clock)
    for minute in (10, 20):
        odds["generated_at"] = f"2026-08-30T01:{minute}:00+00:00"
        clock[0] = datetime(2026, 8, 30, 1, minute + 1, tzinfo=UTC)
        doc, _ = refresh_document(doc, odds)
        record_live_market_revisions(doc, odds["generated_at"], runtime)
        attach(doc, runtime.game_pick_records())
        assert len(runtime.game_pick_records()) == 1 and len(runtime.records()) == 2


def test_a_missing_pick_never_reopens_a_fixture_close_to_the_cutoff(tmp_path, monkeypatch, steady_votes):
    clock = [datetime(2026, 8, 30, 1, 5, tzinfo=UTC)]
    runtime, odds, doc = recorded_before_the_feature(tmp_path, monkeypatch, clock)
    kickoff = datetime.fromisoformat(runtime.records()[0]["kickoff"])
    before = deepcopy(doc["live"][0]["decision_snapshot"])
    for minutes, reopened in ((40, False), (31, False), (20, False), (41, True)):
        odds["generated_at"] = (kickoff - timedelta(minutes=minutes)).isoformat()
        result, _ = refresh_document(deepcopy(doc), odds)
        assert (result["live"][0]["decision_snapshot"] != before) is reopened


def test_a_starter_ruled_out_after_the_record_adds_one_revision_well_before_the_cutoff(tmp_path, monkeypatch, steady_votes):
    """Prices did not move, so only the news can be the reason for the new record."""
    import live_market_refresh as refresh
    clock = [datetime(2026, 8, 30, 1, 5, tzinfo=UTC)]
    runtime = PredictionRuntime(tmp_path / "ledger.jsonl", clock=lambda: clock[0])
    odds = feed()
    doc, _ = refresh_document({"live": [], "past": []}, odds)
    record_live_market_revisions(doc, odds["generated_at"], runtime)
    attach(doc, runtime.game_pick_records())
    assert len(runtime.records()) == 1
    base = refresh.choose_game_pick(doc["live"][0])
    tagged = lambda game: dict(choose(game), **({"starter_out": "with"} if game.get("starter_out") else {}))
    monkeypatch.setattr(refresh, "choose_game_pick", tagged)
    monkeypatch.setattr("prediction_runtime.choose_game_pick", tagged)

    def step(minute):
        clock[0] = datetime(2026, 8, 30, 1, minute, tzinfo=UTC)
        odds["generated_at"] = clock[0].isoformat()
        record_live_market_revisions(refresh_document(doc, odds)[0], odds["generated_at"], runtime)
        attach(doc, runtime.game_pick_records())
        return len(runtime.records())
    assert step(10) == 1
    doc["live"][0]["starter_out"] = {"favours": "home", "out": []}
    assert [step(15), step(20)] == [2, 2]
    (record,), = [runtime.game_pick_records().values()]
    first = deepcopy(doc)
    # Withdrawn news returns to the first content, which must be a new record and not a stopped refresh.
    del doc["live"][0]["starter_out"]
    assert [step(25), step(30)] == [3, 3]
    assert "starter_out" not in next(iter(runtime.game_pick_records().values()))["pick"]
    # A withheld winner decision keeps no prediction_record, yet its pick still follows the news.
    withheld = refresh_document(first, odds)[0]["live"][0]
    withheld.pop("starter_out"); withheld.pop("prediction_record"); withheld.pop("game_pick_news")
    before = withheld["decision_snapshot"]["decision_id"]
    clock[0] = datetime(2026, 8, 30, 1, 35, tzinfo=UTC); odds["generated_at"] = clock[0].isoformat()
    assert refresh_document({"live": [withheld], "past": []}, odds)[0]["live"][0]["decision_snapshot"]["decision_id"] != before
    assert record["pick"]["starter_out"] == "with" and record["pick"]["selection_id"] == base["selection_id"]
