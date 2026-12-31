"""Who is out right now in the KBL, WKBL and V-League, from K-lineup's public tracker.

robots.txt allows these pages (only /api/ is closed) and the site publishes no
terms; both were read on 2026-12-27. The tracker is compiled from news articles,
some by publishers that forbid automated collection, so only the facts are read:
team, player, status and update time. Never store its summaries, headlines or
article links. Reference only: nothing here reaches a probability or a pick (starter_out.py does).
"""
from datetime import datetime, timedelta, timezone
import re
import time

from korean_team_names import TEAMS
from public_tipster_votes import KST, fetch, kickoff

STREAM = "absence_tracker_v1"
CURRENT = "absence_tracker_current"
PUBLISHER, HOST = "K-lineup", "https://klineup.com"
PAGES = {"KOVO남": "vleague-m", "KOVO여": "vleague-w", "KBL": "kbl", "WKBL": "wkbl"}
STATUS = {"OUT": "결장", "Q": "출전 불투명", "RTN": "복귀"}
EVERY = timedelta(minutes=25)  # The caller runs every 15 minutes; read the site every other time.
FRESH = timedelta(hours=6)
AHEAD = timedelta(days=3)


def parse(html, league):
    from bs4 import BeautifulSoup
    title = BeautifulSoup(html, "lxml").find("span", string="부상자 트래커")
    section = title and title.find_parent("section")
    if not section:
        raise ValueError("unknown_page")
    rows = []
    for card in section.select("button"):
        cells = [text.strip() for text in card.stripped_strings]
        status = next((cell for cell in cells if cell in STATUS), None)
        if not status:
            continue  # filter buttons
        after = cells[cells.index(status) + 1:]  # Korean status, team, body part, update time
        teams = [team for team, alias in TEAMS[league].items() if re.search(alias, after[1])] if len(after) > 2 else []
        updated = re.fullmatch(r"(\d{1,2})\. (\d{1,2})\. (\d{2}:\d{2})", after[-1]) if after else None
        if len(teams) != 1 or not updated or after[0] != STATUS[status]:
            raise ValueError("unknown_row")
        rows.append({"team": teams[0], "player": cells[0], "status": STATUS[status],
                     "at": f"{int(updated[1]):02d}.{int(updated[2]):02d} {updated[3]}"})
    count = re.search(r"(\d+)\s*PLAYERS", section.get_text(" ", strip=True))
    if not count or int(count[1]) != len(rows):
        raise ValueError("row_count_mismatch")  # A changed layout must never look like "nobody is out".
    return rows


def changes(before, rows, league, observed_at):
    """One event per player whose status differs from the previous reading, including those dropped from the list."""
    old = {(row["team"], row["player"]): row["status"] for row in before}
    new = {(row["team"], row["player"]): row for row in rows}
    events = [dict(row, event_type="status_change", previous=old.get(key)) for key, row in new.items() if old.get(key) != row["status"]]
    events += [{"team": team, "player": player, "status": "목록에서 빠짐", "previous": status, "event_type": "status_change"}
               for (team, player), status in old.items() if (team, player) not in new]
    return [dict(event, league=league, publisher=PUBLISHER, observed_at=observed_at) for event in events]


def collect(db, session, fixtures=None):
    state = dict((db.get_document(CURRENT) or {}).get("leagues", {}))
    summary, now = {"written": 0, "read": 0, "errors": {}}, datetime.now(timezone.utc)
    for league, path in PAGES.items():
        last = state.get(league)
        if last and now - datetime.fromisoformat(last["observed_at"]) < EVERY:
            continue
        try:
            rows = parse(fetch(session, f"{HOST}/{path}"), league)
        except Exception as exc:  # Keep the last good reading; it expires by itself.
            summary["errors"][league] = str(exc)[:40] if isinstance(exc, ValueError) else type(exc).__name__
            continue
        observed = datetime.now(timezone.utc).isoformat()
        summary["written"] += db.append_events(STREAM, changes((last or {}).get("rows", []), rows, league, observed),
                                               identity_keys=("league", "team", "player", "status", "observed_at"))
        summary["read"] += 1
        state[league] = {"observed_at": observed, "rows": rows}
        time.sleep(1)
    if summary["read"]:
        db.put_document(CURRENT, {"leagues": state}, generated_at=now.isoformat())
    return summary


def for_game(current, game, now):
    """Tracker rows for both teams of a match that starts soon, or None when there is no fresh reading."""
    league = ((current or {}).get("leagues") or {}).get(game.get("league"))
    if not league:
        return None
    observed, start = datetime.fromisoformat(league["observed_at"]), kickoff(game)
    if now - observed > FRESH or not now < start <= now + AHEAD:
        return None
    return [dict(row, publisher=PUBLISHER, url=f"{HOST}/{PAGES[game['league']]}")
            for row in league["rows"] if row["team"] in (game["home"], game["away"])]
