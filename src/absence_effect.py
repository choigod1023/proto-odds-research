"""Does a newly reported absence predict results beyond the odds on sale at that moment?

Every finished KBL, WKBL and V-League match with news about one side only is one
observation: the first price on sale after we saw the news, the last price before
the start, and the final score. The side that gains is the opponent of a newly
missing player, or the team of a returning one. The rule was fixed on 2026-12-28,
before any result was scored: no verdict below MIN_GAMES, and only an interval
excluding zero counts. Everything is recomputed from append-only records.
Reference only: nothing here reaches a probability or a pick (starter_out.py does).
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import math

import absence_news
import absence_tracker
from devig import multiplicative, shin
from korean_team_names import TEAMS
from public_tipster_votes import KST

DOCUMENT = "absence_effect_v1"
EVERY = timedelta(hours=6)
RECENT = timedelta(hours=12)  # An article older than this when we read it is no longer news.
MIN_GAMES = 100
MISSING = {"결장", "출전 불투명"}


def news(tracker, reports):
    """New absences and returns at the time we saw them.

    A league's first tracker reading lists players already out, so it only sets
    the starting state. A player already known to be out is not news again, and
    an article we found late only updates that state.
    """
    first = {}
    for row in tracker:
        first[row["league"]] = min(first.get(row["league"], row["observed_at"]), row["observed_at"])
    out, found = defaultdict(set), []
    for row in sorted([*tracker, *reports], key=lambda row: datetime.fromisoformat(row["observed_at"])):
        missing = out[row["league"], row["team"]]
        known = {name for name in missing if absence_news._same(name, row["player"]) or absence_news._same(row["player"], name)}
        status = row.get("status", "결장")  # An article event is always an absence.
        if status in MISSING:
            kind = None if known else "out"
            missing.add(row["player"])
        else:
            kind = "back" if known and status == "복귀" else None
            missing -= known
        at = datetime.fromisoformat(row["observed_at"])
        late = "published_at" in row and at - datetime.fromisoformat(row["published_at"]) > RECENT
        if kind and not late and row["observed_at"] != first.get(row["league"]):
            found.append({"league": row["league"], "team": row["team"], "kind": kind, "at": at})
    return found


def fixtures(connection, since):
    """Finished matches; match_results keeps the money-line product number and a naive Korean start time."""
    leagues, latest = list(TEAMS), {}
    for row in connection.execute(
            f"""SELECT season,round,game_no,kickoff,league,sport,home_team,away_team,home_score,away_score FROM match_results
                WHERE source='proto' AND result_state='confirmed' AND kickoff>=? AND league IN ({','.join('?' * len(leagues))})
                ORDER BY observed_at""", (since.astimezone(KST).strftime("%Y-%m-%dT%H:%M:%S"), *leagues)):
        game = dict(row)
        game["start"] = datetime.fromisoformat(game["kickoff"]).replace(tzinfo=KST)
        latest[game["league"], game["home_team"], game["away_team"], game["kickoff"]] = game
    return sorted(latest.values(), key=lambda game: game["start"])


def prices(connection, game):
    """Pregame money-line prices as (time, home odds, away odds), oldest first."""
    rows = connection.execute(
        """SELECT observed_at,odds_json FROM odds_snapshots WHERE season=? AND round=? AND game_no=?
           AND market_family='승패' AND n_way=2 AND home=? AND away=? ORDER BY observed_at""",
        (game["season"], game["round"], game["game_no"], game["home_team"], game["away_team"]))
    timed = [(datetime.fromisoformat(row["observed_at"]), *json.loads(row["odds_json"])) for row in rows]
    return [row for row in timed if row[0] < game["start"] and min(row[1:]) > 1]


def score(game, items, history):
    """One observation, or the reason this match cannot be one."""
    favoured = {(row["team"] == game["home_team"]) == (row["kind"] == "back") for row in items}
    if len(favoured) != 1:
        return None, "both_sides"
    seen, side = min(row["at"] for row in items), 0 if favoured.pop() else 1
    after = [row for row in history if row[0] >= seen]
    if not after:
        return None, "no_price_after_news"
    if game["home_score"] == game["away_score"]:
        return None, "no_winner"
    fair = multiplicative if game["sport"] == "bk" else shin
    before = [row for row in history if row[0] < seen]
    chance = lambda row: fair(list(row[1:]))[side]
    won = (game["home_score"] > game["away_score"]) == (side == 0)
    return {"league": game["league"], "home": game["home_team"], "away": game["away_team"], "start": game["start"].isoformat(),
            "news_at": seen.isoformat(), "kinds": sorted({row["kind"] for row in items}), "side": ("home", "away")[side],
            "odds": after[0][1 + side], "chance": round(chance(after[0]), 4), "close": round(chance(after[-1]), 4),
            "before": round(chance(before[-1]), 4) if before else None, "won": won}, None


def interval(values):
    """Mean with a 95% interval; None until there are two values."""
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    half = 1.96 * math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1) / len(values))
    return [round(mean, 4), round(mean - half, 4), round(mean + half, 4)]


def summary(games):
    edge = interval([row["won"] - row["chance"] for row in games])
    verdict = ("collecting" if len(games) < MIN_GAMES else "news_beats_price" if edge[1] > 0
               else "price_beats_news" if edge[2] < 0 else "no_difference")
    return {"games": len(games), "needed": MIN_GAMES, "verdict": verdict, "edge_at_news": edge,
            "edge_at_close": interval([row["won"] - row["close"] for row in games]),
            "move_after_news": interval([row["close"] - row["chance"] for row in games]),
            "return_at_news": interval([row["odds"] * row["won"] - 1 for row in games])}


def measure(connection, found):
    """Attach each piece of news to that team's next match and score the finished ones."""
    if not found:
        return [], {}
    games, assigned, skipped = fixtures(connection, min(row["at"] for row in found)), defaultdict(list), defaultdict(int)
    for row in found:
        for index, game in enumerate(games):
            if game["league"] == row["league"] and row["team"] in (game["home_team"], game["away_team"]) and game["start"] > row["at"]:
                if game["start"] <= row["at"] + absence_tracker.AHEAD:
                    assigned[index].append(row)
                break
    scored = []
    for index, items in sorted(assigned.items()):
        result, reason = score(games[index], items, prices(connection, games[index]))
        if result:
            scored.append(result)
        else:
            skipped[reason] += 1
    return scored, dict(skipped)


def collect(db, session=None, fixtures=None):
    """Runs with the other reference collectors; writes one small document at most every EVERY."""
    now = datetime.now(timezone.utc)
    last = (db.get_document(DOCUMENT) or {}).get("generated_at")
    if last and now - datetime.fromisoformat(last) < EVERY:
        return {"games": None, "errors": {}}
    found = news(db.events(absence_tracker.STREAM), db.events(absence_news.STREAM))
    with db.connect() as connection:
        games, skipped = measure(connection, found)
    result = dict(summary(games), news=len(found), skipped=skipped,
                  by_sport={name: summary([row for row in games if row["league"].startswith("KOVO") == (name == "volleyball")])
                            for name in ("basketball", "volleyball")},
                  # Korean prices open on match morning; only later news can be missing from the opening price.
                  after_open=summary([row for row in games if row["before"] is not None]))
    db.put_document(DOCUMENT, {"generated_at": now.isoformat(), "summary": result, "rows": games}, generated_at=now.isoformat())
    return {"games": len(games), "verdict": result["verdict"], "news": len(found), "skipped": skipped, "errors": {}}
