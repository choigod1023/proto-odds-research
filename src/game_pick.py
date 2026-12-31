"""One pick per fixture: the likeliest full-game selection across every market.

v1 looked at prices of 1.4 or more first in basketball and volleyball. Replaying
2024-2026 showed that floor only cost hits: volleyball 57.2% -> 72.2% and ROI -11.2%
-> -8.1% without it, basketball 53.6% -> 67.4% with ROI unchanged. Shin's margin
removal has the lower log loss except in basketball, which keeps the proportional one.
All sports, 39,426 fixtures: hit 66.5%, ROI -10.1%. Still a losing bet on average, so
records stay unapproved in recommendation_policy.
Mirror of web/src/lib/game-pick.js.
A starter missing his first game (starter_out.py): KBL 2023-2026, 119 fixtures whose best
winner or handicap side faced such a team hit 78.2% against 65.0% in the price (ROI +6.1%,
95% -4.8..+16.5). Basketball puts that side first; volleyball only marks it, being untested.
The probability stays the one in the price, and the pick never flips to the underdog.
"""
from collections import defaultdict
import math

from bets import SEL_NAMES
from devig import multiplicative, shin
from recommendation_policy import recommendation_fields

VERSION = "all-market-pick-v2"
# Picks frozen under v1 are still shown and graded, but counted apart.
VERSIONS = ("all-market-pick-v1", VERSION)
WINNER_MARKETS = {"승패", "승무패"}
TEAM_MARKETS = WINNER_MARKETS | {"핸디캡"}
TEAM_SIDES = {"홈": "home", "핸디홈": "home", "원정": "away", "핸디원정": "away"}
LINE_MARKETS = {"핸디캡", "언더오버"}
# Mirror of HOME_LEAGUES in web/src/lib/pair-picks.js: Korea and Asia, reported apart.
HOME_LEAGUES = frozenset({
    "KBL", "WKBL", "KBO", "NPB", "KOVO남", "KOVO여", "K리그1", "K리그2", "J1리그", "J1백년", "J2리그",
    "J2J3백년", "A리그", "ACLE", "ACL2", "남농EASL", "박신자컵", "남농아컵", "여농아컵"})


def choose(game):
    groups = defaultdict(list)
    for row in game.get("options") or []:
        groups[str(row.get("게임번호") or "")].append(row)
    ranked, fair = [], multiplicative if game.get("sport") == "bk" else shin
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
            probability=round(fair(prices)[prices.index(price)], 9)))
    ranked.sort(key=lambda pick: (-pick["probability"], pick["odds"], pick["selection_id"]))
    first = ranked[0] if ranked else None
    favours = (game.get("starter_out") or {}).get("favours") if game.get("sport") in ("bk", "vl") else None
    if favours not in ("home", "away"):
        return first
    candidate = next((pick for pick in ranked if pick["market"] in TEAM_MARKETS), None) if game["sport"] == "bk" else first
    if candidate and TEAM_SIDES.get(candidate["selection"]) == favours:
        if candidate is not first:
            candidate["replaced"] = {key: first[key] for key in
                ("selection_id", "market", "label", "line", "selection", "odds", "probability")}
        candidate["starter_out"] = "with"
        return candidate
    if first and first["market"] in TEAM_MARKETS:
        first["starter_out"] = "against"
    return first


def _region(records):
    """Results next to the hit rate the prices implied, so a lucky day is not read as skill."""
    from featured_pick import _summary
    decided = [record["pick"]["probability"] for record in records
               if (record["result"] or {}).get("result") in ("hit", "miss")]
    return dict(_summary(records), expected_hit_rate=sum(decided) / len(decided) if decided else None)


def attach(document, records):
    from ai_decision import event_id
    from featured_pick import _summary
    summary, *earlier = (dict(_summary([record for record in records.values()
                                       if record["pick"]["version"] == version]), version=version)
                         for version in reversed(VERSIONS))
    summary["earlier"] = earlier
    current = [record for record in records.values() if record["pick"]["version"] == VERSION]
    summary["regions"] = {
        "home": _region([record for record in current if record.get("league") in HOME_LEAGUES]),
        "overseas": _region([record for record in current if record.get("league") not in HOME_LEAGUES])}
    summary["starter_out"] = {tag: _region([record for record in current
        if record["pick"].get("starter_out") == tag]) for tag in ("with", "against")}
    # Only KBL has a past test, so each league shows for itself whether the rule holds.
    used = [record for record in current if record["pick"].get("starter_out") == "with"]
    summary["starter_out"]["leagues"] = {league: _region([record for record in used if record.get("league") == league])
                                         for league in sorted({record.get("league") or "" for record in used})}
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
