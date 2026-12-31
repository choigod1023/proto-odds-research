"""Which KBL, WKBL and V-League starters miss their first game, from K-lineup's public player lists.

Same source and terms as absence_tracker.py. Only the facts are kept: team, player, average and
update time. The note is read solely for whether a game was already missed and is never stored.
KBL box scores showed prices lag the first game missed and catch up from the second
(info-research/twofold/absence32). WKBL and volleyball have no such history yet.
"""
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
import time

from public_tipster_votes import fetch, kickoff

CURRENT = "starter_out_current"
HOST = "https://klineup.com"
PAGES = {"KBL": "kbl", "WKBL": "wkbl", "KOVO남": "vleague-m", "KOVO여": "vleague-w"}
CODES = {
    "KBL": {"db": "원주DB", "kcc": "부산KCC", "kgc": "안양정관", "kogas": "한국가스", "kt": "KT소닉붐", "lg": "창원LG", "mobis": "울산모비", "samsung": "서울삼성", "sk": "서울SK", "sono": "고양소노"},
    "WKBL": {"bnk": "BNK썸", "hana": "하나은행", "kb": "KB스타즈", "samsunglife": "삼성생명", "shinhan": "신한은행", "woori": "우리은행"},
    "KOVO남": {"hyundaicap": "현대캐피", "kbinsure": "KB손보", "kepco": "한국전력", "koreanair": "대한항공", "oksavings": "OK저축", "samsungfire": "삼성화재", "woori": "우리카드"},
    "KOVO여": {"expressway": "도로공사", "gscaltex": "GS칼텍스", "hdec": "현대건설", "heungkuk": "흥국생명", "ibk": "IBK기업", "kgcw": "대전정관", "soop": "SOOP"},
}
GAMES, MINUTES = 5, 25
SET_POINTS = 3  # Volleyball lists no playing time; fixed on 2026-12-31 before any result.
EVERY, FRESH, AHEAD = timedelta(minutes=55), timedelta(hours=6), timedelta(days=3)
MISSED = re.compile(r"(?:출전하지|나서지|뛰지) (?:않았|못했)|결장했|까지 결장|결장 중|결장이 (?:길|이어|장기)|연속 결장|엔트리에서 제외|\d+일[^.]*전[^.]{0,4} 결장(?!이? ?(?:예정|예상|확정|유력|가능|한다|할))")


def parse(html, league):
    chunks = re.findall(r'self\.__next_f\.push\(\[1,\s*("(?:[^"\\]|\\.)*")\s*\]\)', html)
    try:
        text = "".join(json.loads(match) for match in chunks)
    except (json.JSONDecodeError, TypeError):
        raise ValueError("stream_invalid") from None
    marker = '"players":'
    at = text.find(marker)
    try:
        players, _ = json.JSONDecoder().raw_decode(text[at + len(marker):].lstrip()) if at >= 0 else (None, 0)
    except (json.JSONDecodeError, TypeError):
        players = None
    if not isinstance(players, list) or not players:
        raise ValueError("players_missing")
    rows = []
    for item in players:
        team = CODES.get(league, {}).get(str(item.get("teamId", "")).lower()) if isinstance(item, dict) else None
        if not team:
            raise ValueError("unknown_team")
        record, injury = item.get("record") or {}, item.get("injury") or {}
        if item.get("status") != "OUT":
            continue
        try:
            games = int(record["경기"])
            if league.startswith("KOVO"):
                key, average, least = "set_points", int(record["득점"]) / int(record["세트"]), SET_POINTS
            else:
                minute, second = map(int, record["출전시간"].split(":"))
                key, average, least = "minutes", minute + second / 60, MINUTES
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue  # not played yet
        if games < GAMES or average < least:
            continue
        rows.append({"team": team, "player": item["name"], key: round(average, 2),
                     "missed": bool(MISSED.search(str(injury.get("description", "")))), "at": injury.get("updatedAt")})
    return rows


def collect(db, session, fixtures=None):
    state = dict((db.get_document(CURRENT) or {}).get("leagues", {}))
    summary, now = {"read": 0, "errors": {}}, datetime.now(timezone.utc)
    requested = False
    for league, path in PAGES.items():
        last = state.get(league)
        if last and now - datetime.fromisoformat(last["observed_at"]) < EVERY:
            continue
        if requested:
            time.sleep(1)
        requested = True
        try:
            html = fetch(session, f"{HOST}/{path}/players")
        except Exception as exc:
            summary["errors"][league] = type(exc).__name__
            continue
        try:
            rows = parse(html, league)
        except ValueError as exc:
            summary["errors"][league] = str(exc)
            continue
        # Notes are refreshed after each missed game, so keep when we first saw him out.
        seen = {(row["team"], row["player"]): row.get("since") for row in (last or {}).get("rows", [])}
        for row in rows:
            row["since"] = seen.get((row["team"], row["player"])) or datetime.now(timezone.utc).isoformat()
        state[league] = {"observed_at": datetime.now(timezone.utc).isoformat(), "rows": rows}
        summary["read"] += 1
    if summary["read"]:
        db.put_document(CURRENT, {"leagues": state}, generated_at=now.isoformat())
    return summary


def signal(current, game, games, now):
    league = game.get("league")
    data = ((current or {}).get("leagues") or {}).get(league)
    if not data:
        return None
    try:
        start = kickoff(game)
        observed = datetime.fromisoformat(data["observed_at"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if observed.tzinfo is None or not timedelta(0) <= now - observed <= FRESH or not now < start <= now + AHEAD:
        return None
    # Find each side's most recent fixture and reject a team with a later fixture before this one.
    team_previous = {}
    for team in (game.get("home"), game.get("away")):
        starts = [_safe_start(row) for row in games if row.get("league") == league and row is not game
                  and team in (row.get("home"), row.get("away"))]
        starts = [value for value in starts if value is not None and value < start]
        team_previous[team] = max(starts) if starts else None
    counts = {game["home"]: 0, game["away"]: 0}
    selected = []
    for row in data.get("rows", []):
        team = row.get("team")
        if team not in counts or row.get("missed") is not False:
            continue
        try:
            at = datetime.fromisoformat(str(row["at"]).replace("Z", "+00:00"))
            since = datetime.fromisoformat(row["since"]) if row.get("since") else at
        except (KeyError, TypeError, ValueError):
            continue
        previous = team_previous[team]
        if at.tzinfo is None or at < start - AHEAD or at >= start or (previous and min(at, since) <= previous):
            continue
        if previous is not None and previous > now:
            continue
        counts[team] += 1
        selected.append({key: row[key] for key in ("team", "player", "minutes", "set_points") if key in row})
    home, away = counts[game["home"]], counts[game["away"]]
    if home == away:
        return None
    return {"favours": "away" if home > away else "home", "out": selected}


def _safe_start(game):
    try:
        return kickoff(game)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def attach(document, current, now=None):
    now = now or datetime.now(timezone.utc)
    games = [*(document.get("live") or []), *(document.get("past") or [])]
    changed = 0
    for game in document.get("live") or []:
        if game.get("league") not in PAGES:
            continue
        start = _safe_start(game)
        if start is None or start <= now:
            continue
        value = signal(current, game, games, now)
        if value is None:
            changed += int(game.pop("starter_out", None) is not None)
        elif game.get("starter_out") != value:
            game["starter_out"] = value
            changed += 1
    return changed


def attach_recent(document):
    from runtime_db import RuntimeDatabase, database_enabled
    if not database_enabled():
        return 0
    try:
        return attach(document, RuntimeDatabase().get_document(CURRENT))
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return 0
