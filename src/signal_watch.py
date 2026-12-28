"""Do five fixed signals keep beating the Proto price on matches nobody has looked at yet?

Three came out of the 2026-12-28 study as the only leads worth following, and none
survived correction for the number of ideas tried. The rules and SINCE (the first
day after the study's data) were fixed before any later result was read. Each
signal gets one verdict, on its first NEEDED matches, so watching the score
cannot create a finding. Reference only: nothing here reaches a probability or a pick.

The one-run signals were added on 2026-12-28, after the season, so their first match is
in 2027. The middle price of 승①패 (a one-run game) hit 2.5 points more often than its
price said over 9,826 past games, yet still lost 6.7% per bet. It was first spotted on
most of that data, so only new games can settle it. Hits stay near 29%. MLB has its own
verdict because it showed the larger edge and would otherwise decide Korea and Japan too.
"""
from datetime import datetime, timedelta, timezone
import json
import math
import re

from absence_effect import interval
from devig import multiplicative, shin
from public_tipster_votes import KST

DOCUMENT = "signal_watch_v1"
EVERY = timedelta(hours=6)
SINCE = "2026-12-16T15:00:00"  # Midnight on 17 December in Korea.
CUTOFF = timedelta(minutes=30)  # Picks are fixed 30 minutes before the start.
ABANDON = timedelta(days=10)  # A product with no result by then was cancelled.
MOVE = .12  # Log-odds; about three points of probability near an even price.
# One-run counts give about 80% power for the 2025-26 edges: 2.4 points (KBO, NPB) and 3.4 (MLB).
NEEDED = {"women_volleyball_under": 120, "basketball_line_move": 200, "football_price_move": 200,
          "korea_japan_one_run": 3000, "mlb_one_run": 1500}
RESULTS = {"핸디승": 0, "핸디패": 1, "언더": 0, "오버": 1}
ONE_RUN, ONE_RUN_RESULTS = "승①패", {"홈승": 0, "①": 1, "홈패": 2}
ONE_RUN_LEAGUES = ("KBO", "NPB", "MLB")


def start_of(text, seen):
    """Product dates carry no year; take the one closest to when we saw the row."""
    found = re.match(r"(\d\d)\.(\d\d)\D*(\d\d):(\d\d)$", text or "")
    if not found:
        return None
    month, day, hour, minute = map(int, found.groups())
    options = []
    for year in (seen.year - 1, seen.year, seen.year + 1):
        try:
            options.append(datetime(year, month, day, hour, minute, tzinfo=KST))
        except ValueError:
            pass
    return min(options, key=lambda start: abs(start - seen), default=None)


def number(label):
    found = re.search(r"[-+]?\d+(?:\.\d+)?", label or "")
    return float(found.group()) if found else None


def chance(sport, odds, side=0):
    return (multiplicative if sport == "bk" else shin)(list(odds))[side]


def log_odds(value):
    return math.log(value / (1 - value))


def signal(product):
    """(signal name, side) the rules point at, or None. Side 0 is the home handicap or under."""
    if product["family"] == ONE_RUN:
        return "mlb_one_run" if product["league"] == "MLB" else "korea_japan_one_run", 1
    if product["league"] == "KOVO여" and product["family"] == "언더오버":
        return "women_volleyball_under", 0
    if product["sport"] == "bk":
        first, last = number(product["first_label"]), number(product["label"])
        if first is None or last is None or first == last:
            return None
        # A higher total points to over; a lower home handicap means a stronger home side.
        return "basketball_line_move", int(last > first)
    if product["sport"] == "sc" and product["changes"] >= 2:
        move = log_odds(chance("sc", product["odds"])) - log_odds(chance("sc", product["first_odds"]))
        if abs(move) >= MOVE:
            return "football_price_move", int(move < 0)
    return None


def follow(products, row):
    """Apply one stored row; return a scored observation when it settles a product."""
    key = f"{row['season']}|{row['round']}|{row['game_no']}"
    seen, product = datetime.fromisoformat(row["observed_at"]), products.get(key)
    results = ONE_RUN_RESULTS if row["market_family"] == ONE_RUN else RESULTS
    if row["result"] == "경기전":
        start, odds = start_of(row["date_text"], seen), json.loads(row["odds_json"] or "[]")
        if not start or seen > start - CUTOFF or len(odds) != len(set(results.values())) or min(odds) <= 1:
            return None
        label = row["market_label"]
        if not product:
            product = products[key] = {"sport": row["sport"], "league": row["league"], "family": row["market_family"],
                                       "first_label": label, "label": None}
        if label != product["label"]:  # Prices for different lines are not comparable.
            product.update(label=label, first_odds=odds, odds=odds, changes=0)
        elif odds != product["odds"]:
            product.update(odds=odds, changes=product["changes"] + 1)
        product.update(home=row["home"], away=row["away"], start=start.isoformat())
        return None
    if not product or row["result"] not in results:
        return None  # Never on sale while we watched, or still being played.
    del products[key]
    if row["market_label"] != product["label"] or not (found := signal(product)):
        return None  # The line changed after our cutoff, so this result is for another bet.
    name, side = found
    won = results[row["result"]] == side
    return {"signal": name, "match": "|".join((product["league"], product["home"], product["away"], product["start"])),
            "family": product["family"], "label": product["label"], "side": side, "odds": product["odds"][side],
            "chance": round(chance(product["sport"], product["odds"], side), 4), "won": won}


def summary(name, rows):
    """Products of one match share its result, so each match counts once."""
    matches = {}
    for row in rows:
        if row["signal"] == name:
            matches.setdefault(row["match"], []).append(row)
    ordered = [matches[key] for key in sorted(matches, key=lambda key: (datetime.fromisoformat(key.rsplit("|", 1)[1]), key))]
    mean = lambda value, groups: [sum(map(value, group)) / len(group) for group in groups]
    edge, needed = lambda row: row["won"] - row["chance"], NEEDED[name]
    judged = interval(mean(edge, ordered[:needed])) if len(ordered) >= needed else None
    verdict = ("collecting" if not judged else "beats_price" if judged[1] > 0
               else "worse_than_price" if judged[2] < 0 else "no_difference")
    return {"matches": len(ordered), "products": sum(map(len, ordered)), "needed": needed, "verdict": verdict,
            "edge": interval(mean(edge, ordered)),
            "return": interval(mean(lambda row: row["odds"] * row["won"] - 1, ordered))}


def collect(db, session=None, fixtures=None):
    """Reads only rows stored since the previous run; writes one document at most every EVERY."""
    now = datetime.now(timezone.utc)
    state = db.get_document(DOCUMENT) or {"cursor": 0, "products": {}, "rows": []}
    if state.get("generated_at") and now - datetime.fromisoformat(state["generated_at"]) < EVERY:
        return {"signals": None, "errors": {}}
    products, rows, cursor = state["products"], state["rows"], state["cursor"]
    where, value = ("id>?", cursor) if cursor else ("observed_at>=?", SINCE)
    with db.connect() as connection:
        for row in connection.execute(
                f"""SELECT id,observed_at,season,round,game_no,sport,league,market_family,market_label,home,away,date_text,odds_json,result
                    FROM odds_snapshots WHERE {where} AND ((n_way=2 AND market_family IN ('핸디캡','언더오버') AND (sport IN ('bk','sc') OR league='KOVO여'))
                         OR (n_way=3 AND market_family='{ONE_RUN}' AND league IN {ONE_RUN_LEAGUES})) ORDER BY {'id' if cursor else 'observed_at,id'}""", (value,)):
            cursor = max(cursor, row["id"])
            if scored := follow(products, row):
                rows.append(scored)
    products = {key: item for key, item in products.items() if datetime.fromisoformat(item["start"]) > now - ABANDON}
    signals = {name: summary(name, rows) for name in NEEDED}
    db.put_document(DOCUMENT, {"generated_at": now.isoformat(), "since": SINCE, "signals": signals, "cursor": cursor,
                               "products": products, "rows": rows}, generated_at=now.isoformat())
    return {"signals": {name: [item["matches"], item["verdict"], item["edge"]] for name, item in signals.items()},
            "waiting": len(products), "errors": {}}
