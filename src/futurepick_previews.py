"""FuturePick's free per-match picks for Korean basketball and volleyball.

Reference only. 250 picks from October to December 2026 settled on the official
slip returned -8.0% against -19.5% for the favourite, but the interval of the
difference still includes zero, so these events live in their own stream and
never join the tipster electorate, a probability or a recommendation. Only the
stated pick, posted price, link and times are kept; article text is not stored.
"""
from datetime import datetime, timedelta, timezone
import re
import sqlite3
import time

from korean_team_names import TEAMS, names
from public_tipster_votes import KST, MAX_PAGE_BYTES, fetch, fixture_key, kickoff, stamp

SOURCE = STREAM = "futurepick_public_pick_v1"
INTAKE = "futurepick_public_intake"
AGREEMENT = "tipster_agreement_v1"
HOST = "https://future-pick.com"
SITEMAP = f"{HOST}/sitemap.xml"
LEAGUES = {"kbl": "KBL", "wkbl": "WKBL", "kovo": "KOVO남", "wkovo": "KOVO여"}
MAX_ARTICLES = 8
LINK = re.compile(re.escape(HOST) + r"/originals/((kbl|wkbl|kovo|wkovo)-\d+-vs-\d+-(\d{8})(?:-column)?)(?=<|$)")
HEAD = re.compile(r"(\d{4})년 (\d{1,2})월 (\d{1,2})일 \(.\) (\d{1,2}):(\d{2}) KST")
PICK = re.compile(r"픽 (?:(언더|오버) (\d+(?:\.\d+)?)|([^픽]{1,18}?) ([-+]\d+(?:\.\d+)?)|([^픽]{1,18}?) 승리?) 배당 (\d+(?:\.\d+)?) 시그널")


def links(xml, now):
    """Posts whose own address dates the match today or tomorrow in Korea."""
    today = now.astimezone(KST).date()
    days = {(today + timedelta(days=n)).strftime("%Y%m%d") for n in (0, 1)}
    return [f"{HOST}/originals/{m[1]}" for m in LINK.finditer(xml) if m[3] in days]


def picks(text, pair):
    """Stated picks as (market, selection, home line or total, posted price)."""
    found = {}
    for m in PICK.finditer(text):
        price = float(m[6])
        if m[1]:
            row = ("언더오버", m[1], float(m[2]), price)
        else:
            sides = [i for i in (0, 1) if re.search(pair[i], re.sub(r"\s", "", m[3] or m[5]))]
            if len(sides) != 1:
                continue
            i = sides[0]
            row = (("핸디캡", ("핸디홈", "핸디원정")[i], float(m[4]) * (1, -1)[i], price) if m[3]
                   else ("승패", ("홈", "원정")[i], None, price))
        # Two writers on opposite sides of one market state no single opinion.
        found[row[0]] = row if row[0] not in found or found[row[0]][1:3] == row[1:3] else None
    return [row for row in found.values() if row]


def parse(url, html, observed_at, fixtures):
    from bs4 import BeautifulSoup
    slug = LINK.search(url)
    soup = BeautifulSoup(html, "lxml")
    title = soup.title.get_text(strip=True) if soup.title else ""
    meta = {k: soup.select_one(f'meta[property="article:{k}_time"]') for k in ("published", "modified")}
    for tag in soup(["script", "style"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    head, versus = HEAD.search(text), re.match(r"(.+?) vs (.+?) (?:칼럼|프리뷰|분석)", title)
    if not slug or not head or not versus or not all(meta.values()):
        raise ValueError("unknown_page")
    league, start = LEAGUES[slug[2]], datetime(*map(int, head.groups()), tzinfo=KST)
    sides, matches = [re.sub(r"\s", "", versus[i]) for i in (1, 2)], []
    for game in fixtures:
        try:
            if game["league"] != league or kickoff(game) != start:
                continue
            pair = names(game)
        except (KeyError, TypeError, ValueError):
            continue
        if all(pair) and all(re.search(pair[i], sides[i]) for i in (0, 1)):
            matches.append((game, pair))
    if len({str(fixture_key(game)) for game, _ in matches}) != 1:
        raise ValueError("unmatched_or_ambiguous_fixture")
    published, modified, observed = stamp(meta["published"]["content"]), stamp(meta["modified"]["content"]), stamp(observed_at)
    if not published <= modified <= observed < start:
        raise ValueError("outside_pregame_window")
    game, pair = matches[0]
    rows = picks(text, pair)
    if not rows:
        raise ValueError("no_stated_pick")
    return [{"source": SOURCE, "event_type": "first_observed", "pick_id": f"{slug[1]}:{market}", "source_url": url,
             "fixture": fixture_key(game), "market": market, "selection": selection, "line": line, "posted_odds": price,
             "published_at": published.isoformat(), "observed_at": observed.isoformat()}
            for market, selection, line, price in rows]


def fetch_sitemap(session):
    with session.get(SITEMAP, timeout=(5, 12), stream=True, allow_redirects=False) as r:
        if r.status_code != 200 or "xml" not in r.headers.get("Content-Type", ""):
            raise ValueError("not_xml_200")
        data, started = bytearray(), time.monotonic()
        for part in r.iter_content(32768):
            data.extend(part)
            if len(data) > MAX_PAGE_BYTES or time.monotonic() - started > 20:
                raise ValueError("response_budget_exceeded")
    return data.decode("utf-8")


def collect(db, session, fixtures):
    seen = list((db.get_document(INTAKE) or {}).get("seen", []))
    now, found, summary = datetime.now(timezone.utc), [], {"written": 0, "rejected": {}, "errors": {}}
    try:
        found = links(fetch_sitemap(session), now)
    except Exception as exc:  # Reference only: report and leave the other sources alone.
        summary["errors"]["sitemap"] = type(exc).__name__
    for url in [link for link in dict.fromkeys(found) if link not in seen][:MAX_ARTICLES]:
        try:
            events = parse(url, fetch(session, url), datetime.now(timezone.utc).isoformat(), fixtures)
            summary["written"] += db.append_events(STREAM, events, identity_keys=("source", "pick_id"))
        except ValueError as exc:
            reason = str(exc)
            summary["rejected"][reason] = summary["rejected"].get(reason, 0) + 1
            if reason == "unmatched_or_ambiguous_fixture":
                continue  # The slip may list this match later; read it again next time.
        except Exception as exc:
            summary["errors"][url.rsplit("/", 1)[1]] = type(exc).__name__
            continue
        seen.append(url)
    observed = datetime.now(timezone.utc).isoformat()
    db.put_document(INTAKE, dict(summary, seen=seen[-200:], observed_at=observed), generated_at=observed)
    return summary


def label(row, game):
    if row["market"] == "언더오버":
        return f"{row['selection']} {row['line']:g}"
    home = row["selection"] in ("홈", "핸디홈")
    team = game["home" if home else "away"]
    return f"{team} 승" if row["line"] is None else f"{team} {row['line'] * (1 if home else -1):+g}"


def attach(document, rows):
    """List the stated picks on their match card. Returns how many cards changed."""
    by_fixture = {}
    for row in rows:
        if row.get("source") == SOURCE:
            by_fixture.setdefault(str(row["fixture"]), {})[row["pick_id"]] = row
    changed = 0
    for game in document.get("live") or []:
        try:
            found = by_fixture.get(str(fixture_key(game)))
        except (KeyError, TypeError, ValueError):
            continue
        if not found:
            continue
        value = {"publisher": "퓨처픽", "picks": list(dict.fromkeys(label(row, game) for row in found.values())),
                 "sides": [{key: row[key] for key in ("market", "selection", "line")} for row in found.values()],
                 "url": next(iter(found.values()))["source_url"]}
        if game.get("outside_picks") != value:
            game["outside_picks"] = value
            changed += 1
    return changed


def agreement(sides, pick):
    """Whether the stated pick on the same product backs or opposes ours; None if there is none."""
    same = {side["selection"] for side in sides or []
            if side["market"] == pick["market"] and (side["line"] is None or side["line"] == pick["line"])}
    return None if len(same) != 1 else "agree" if pick["selection"] in same else "oppose"


def track_agreement(db, document, records, now=None):
    """Keep, before kickoff, how the source stood against each frozen pick, and grade both groups."""
    from ai_decision import event_id
    from featured_pick import _summary
    now = now or datetime.now(timezone.utc)
    rows = []
    for game in document.get("live") or []:
        event = game.get("event_id") or event_id(game)
        record = records.get(event)
        stance = record and agreement((game.get("outside_picks") or {}).get("sides"), record["pick"])
        if stance and now < datetime.fromisoformat(record["kickoff"]):
            rows.append({"event": event, "snapshot": record["prediction_snapshot_id"], "stance": stance,
                         "publisher": SOURCE, "observed_at": now.isoformat()})
    if rows:
        db.append_events(AGREEMENT, rows, identity_keys=("event", "snapshot", "stance"))
    stances = {}
    for row in db.iter_events(AGREEMENT):
        if (records.get(row["event"]) or {}).get("prediction_snapshot_id") == row["snapshot"]:
            stances[row["event"]] = row["stance"]
    summary = {name: _summary([records[event] for event, stance in stances.items() if stance == name])
               for name in ("agree", "oppose")}
    changed = document.get("tipster_agreement_performance") != summary
    document["tipster_agreement_performance"] = summary
    return int(changed)


def attach_recent(document, records=None):
    """Fail-open: a missing or unreadable reference never holds back recommendations."""
    from runtime_db import RuntimeDatabase, database_enabled
    if not database_enabled():
        return 0
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
        db = RuntimeDatabase()
        changed = attach(document, list(db.iter_events(STREAM, since=since)))
        return changed + (track_agreement(db, document, records) if records is not None else 0)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return 0
