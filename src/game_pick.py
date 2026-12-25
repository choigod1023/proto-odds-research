"""One pick per fixture: the likeliest full-game selection across every market.

Basketball and volleyball favourites pay about 1.3, so those sports first look at
prices of 1.4 or more; their ROI did not get worse for it, only the hit rate fell.
Replay (2024-2026, 38,589 fixtures, one pick each): hit 63.9% and ROI -10.3%,
against 56.7% and -12.2% when only 승패/승무패 was allowed. Still a losing bet on
average, so records stay unapproved in recommendation_policy.
Mirror of web/src/lib/game-pick.js.
"""
from collections import defaultdict
import math

from bets import SEL_NAMES
from recommendation_policy import recommendation_fields

VERSION = "all-market-pick-v1"
MIN_ODDS = {"bk": 1.4, "vl": 1.4}
WINNER_MARKETS = {"승패", "승무패"}
LINE_MARKETS = {"핸디캡", "언더오버"}


def choose(game):
    groups = defaultdict(list)
    for row in game.get("options") or []:
        groups[str(row.get("게임번호") or "")].append(row)
    ranked = []
    for number, rows in groups.items():
        first = rows[0]
        market, label, line = first.get("market"), first.get("label") or "", first.get("line")
        scope = first.get("settlement_scope") or ""
        if market in WINNER_MARKETS and not label:
            rule = "official_winner"
        elif market in LINE_MARKETS and first.get("period") == "full_game" and ":" in scope \
                and type(line) in (int, float) and math.isfinite(line):
            rule = scope.split(":", 1)[1]
        else:
            continue  # 홀짝, 전반, 정산 기준이 확인되지 않은 상품
        names = SEL_NAMES.get((market, first.get("n_way")))
        if not number.isdigit() or not names or len(rows) != len(names) \
                or {row.get("선택") for row in rows} != set(names):
            continue
        if any((row.get("market"), row.get("label") or "", row.get("line"),
                row.get("settlement_scope") or "") != (market, label, line, scope) for row in rows):
            continue
        prices = [row.get("배당") for row in rows]
        if any(type(price) not in (int, float) or not math.isfinite(price) or price <= 1
               for price in prices):
            continue
        price = min(prices)
        if prices.count(price) != 1:
            continue
        row = rows[prices.index(price)]
        if not row.get("selection_id") or not row.get("offer_id"):
            continue
        ranked.append(dict(
            version=VERSION, **recommendation_fields(VERSION), selection_id=row["selection_id"],
            offer_id=row["offer_id"], market=market, label=label, line=line, selection=row["선택"],
            game_no=number, odds=price, settlement_rule=rule,
            probability=1 / (price * sum(1 / value for value in prices))))
    floor = MIN_ODDS.get(game.get("sport"), 1)
    return min(ranked, key=lambda pick: (pick["odds"] < floor,
                                        -pick["probability"], pick["odds"], pick["selection_id"]),
               default=None)


def attach(document, records):
    from ai_decision import event_id
    from featured_pick import _summary
    summary = dict(_summary(list(records.values())), version=VERSION)
    changed = document.get("game_pick_performance") != summary
    document["game_pick_performance"] = summary
    for section in ("live", "past"):
        for game in document.get(section) or []:
            record = records.get(game.get("event_id") or event_id(game))
            if record and game.get("game_pick_record") != record:
                game["game_pick_record"] = record
                changed = True
            elif not record and game.pop("game_pick_record", None):
                changed = True
    return changed
