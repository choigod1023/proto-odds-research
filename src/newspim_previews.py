"""Newspim's per-match AI previews for Korean basketball and volleyball.

Reference only. 36 graded basketball previews of December 2026 were right 15
times, so these events live in their own stream and never join the tipster
electorate, a probability or a recommendation. Only the stated side, link and
times are kept; article text is not stored.
"""
from datetime import datetime, timedelta, timezone
import re
import sqlite3

from public_tipster_votes import KST, fetch, fixture_key, kickoff, stamp

SOURCE = STREAM = "newspim_ai_preview_v1"
INTAKE = "newspim_preview_intake"
HOST = "https://www.newspim.com"
LISTS = [f"{HOST}/news/lists/?category_cd={code}" for code in ("111060", "111070")]  # basketball, volleyball
MAX_ARTICLES = 8
# How headlines and conclusions name each team, keyed by the team name on the proto slip.
TEAMS = {
    "KBL": {"원주DB": "DB", "창원LG": "LG", "안양정관": "정관장", "KT소닉붐": "KT|소닉붐", "한국가스": "가스공사",
            "울산모비": "모비스", "부산KCC": "KCC", "서울SK": "SK", "서울삼성": "삼성", "고양소노": "소노"},
    "WKBL": {"KB스타즈": "KB", "삼성생명": "삼성생명", "신한은행": "신한", "우리은행": "우리은행",
             "하나은행": "하나", "BNK썸": "BNK"},
    "KOVO남": {"현대캐피": "현대캐피탈", "KB손보": "KB손", "OK저축": "OK", "한국전력": "한국전력|한전",
              "삼성화재": "삼성화재", "대한항공": "대한항공", "우리카드": "우리카드"},
    "KOVO여": {"도로공사": "도로공사", "현대건설": "현대건설", "대전정관": "정관장", "흥국생명": "흥국",
              "IBK기업": "기업은행|IBK", "GS칼텍스": "GS", "SOOP": "SOOP"},
}
TITLE = re.compile(r"\[AI\s?프리뷰\]\s*(\d{1,2})일\s*(KBL|WKBL|KOVO)\s")
VERDICT = re.compile(r"([가-힣A-Za-z0-9 ]{2,20}?)(?:의|이|가)?\s*(?:(?:매우|다소|아주)\s)?(?:근소한|박빙|미세한|약간의)?\s*"
                     r"(?:세트스코어 \d-\d\s*)?(?:(?:승리|우세)[를가]?\s*(?:조심스럽게 |다소 )?(?:예상|전망)|우세할 것으로 (?:예상|전망))")


def names(game):
    aliases = TEAMS[game["league"]]
    return [aliases.get(game[side]) for side in ("home", "away")]


def side_of(text, pair):
    """The one side a conclusion favours, or None when it names neither or both."""
    found = {i for match in VERDICT.finditer(text) for i in (0, 1)
             if re.search(pair[i], match[1][-14:]) and not re.search(pair[1 - i], match[1][-14:])}
    return ("홈", "원정")[found.pop()] if len(found) == 1 else None


def parse(url, html, observed_at, fixtures):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    title = soup.title.get_text(strip=True) if soup.title else ""
    head, meta = TITLE.search(title), soup.select_one('meta[property="article:published_time"]')
    body = soup.select_one('#news-contents, .contents, [itemprop="articleBody"]')
    if not head or not meta or not body:
        raise ValueError("unknown_page")
    published, observed = stamp(meta["content"]), stamp(observed_at)
    compact, matches = re.sub(r"\s", "", title), []
    for game in fixtures:
        try:
            start = kickoff(game)
            pair = names(game) if str(game["league"]).startswith(head[2]) and game["league"] in TEAMS else [None]
        except (KeyError, TypeError, ValueError):
            continue
        local = published.astimezone(KST)
        if (all(pair) and all(re.search(name, compact) for name in pair) and start.day == int(head[1])
                and 0 <= (start.date() - local.date()).days <= 2):
            matches.append((game, start, pair))
    if len({str(fixture_key(game)) for game, _, _ in matches}) != 1:
        raise ValueError("unmatched_or_ambiguous_fixture")
    game, start, pair = matches[0]
    if not published <= observed < start:
        raise ValueError("outside_pregame_window")
    text = re.sub(r"\s+", " ", body.get_text(" ", strip=True))
    side = side_of(text.split("종합 전망", 1)[1], pair) if "종합 전망" in text else None
    if side is None:
        raise ValueError("no_stated_side")
    return {"source": SOURCE, "event_type": "first_observed", "pick_id": url.rsplit("/", 1)[1], "source_url": url,
            "fixture": fixture_key(game), "side": side, "published_at": published.isoformat(),
            "observed_at": observed.isoformat()}


def collect(db, session, fixtures):
    from bs4 import BeautifulSoup, SoupStrainer
    seen = list((db.get_document(INTAKE) or {}).get("seen", []))
    links, summary = [], {"written": 0, "rejected": {}, "errors": {}}
    for url in LISTS:
        try:
            soup = BeautifulSoup(fetch(session, url), "lxml", parse_only=SoupStrainer("a"))
        except Exception as exc:  # One failed list must not hide the other sport.
            summary["errors"][url[-6:]] = type(exc).__name__
            continue
        links += [HOST + a["href"] for a in soup.select('a[href^="/news/view/"]')
                  if re.fullmatch(r"/news/view/\d+", a["href"]) and TITLE.search(a.get_text(" ", strip=True))]
    for url in [link for link in dict.fromkeys(links) if link not in seen][:MAX_ARTICLES]:
        try:
            event = parse(url, fetch(session, url), datetime.now(timezone.utc).isoformat(), fixtures)
            summary["written"] += db.append_events(STREAM, [event], identity_keys=("source", "pick_id"))
        except ValueError as exc:
            summary["rejected"][str(exc)[:60]] = summary["rejected"].get(str(exc)[:60], 0) + 1
            if str(exc) == "unmatched_or_ambiguous_fixture":
                continue  # The round may simply not be on sale yet; look again next time.
        except Exception as exc:
            summary["errors"][url.rsplit("/", 1)[1]] = type(exc).__name__
            continue
        seen.append(url)
    observed = datetime.now(timezone.utc).isoformat()
    db.put_document(INTAKE, dict(summary, seen=seen[-200:], observed_at=observed), generated_at=observed)
    return summary


def attach(document, rows):
    """Show the stated side on its match card. Returns how many cards changed."""
    by_fixture = {str(row["fixture"]): row for row in rows if row.get("source") == SOURCE}
    changed = 0
    for game in document.get("live") or []:
        try:
            row = by_fixture.get(str(fixture_key(game)))
        except (KeyError, TypeError, ValueError):
            continue
        if row is None:
            continue
        value = {"publisher": "뉴스핌 AI 프리뷰", "side": row["side"], "team": game["home" if row["side"] == "홈" else "away"],
                 "url": row["source_url"], "published_at": row["published_at"]}
        if game.get("outside_preview") != value:
            game["outside_preview"] = value
            changed += 1
    return changed


def attach_recent(document):
    """Fail-open: a missing or unreadable reference never holds back recommendations."""
    from runtime_db import RuntimeDatabase, database_enabled
    if not database_enabled():
        return 0
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
        return attach(document, list(RuntimeDatabase().iter_events(STREAM, since=since)))
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return 0
