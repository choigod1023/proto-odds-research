from copy import deepcopy
from datetime import datetime, timezone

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


def test_picks_across_markets_and_keeps_a_price_floor_for_basketball_and_volleyball():
    assert choose({"sport": "bs", "options": OPTIONS})["market"] == "승패"
    for sport in ("bk", "vl"):
        pick = choose({"sport": sport, "options": OPTIONS})
        assert (pick["market"], pick["selection"], pick["settlement_rule"]) == ("핸디캡", "핸디홈", "handicap_half")
        assert pick["recommendation_status"] == "pass"
    assert choose({"sport": "bk", "options": OPTIONS[:2]})["odds"] == 1.2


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
