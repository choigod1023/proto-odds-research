"""Players reported out before Korean basketball and volleyball matches.

Collected to learn whether absences known before the odds close improve a pick.
Until that is measured they are shown with their source and never touch a
probability or a recommendation. Only the team, player, link and publication
time are kept; article text is not stored. Both publishers' robots.txt and terms
were read on 2026-12-27; do not add one that forbids automated collection.
"""
from datetime import datetime, timedelta, timezone
import re
import sqlite3
import time

from absence_tracker import CURRENT, for_game
from korean_team_names import TEAMS
from public_tipster_votes import KST, MAX_PAGE_BYTES, fetch, kickoff, stamp

STREAM = "absence_news_v1"
INTAKE = "absence_news_intake"
FEEDS = {"루키": "https://www.rookie.co.kr/rss/allArticle.xml", "STN": "https://www.stnsports.co.kr/rss/allArticle.xml"}
MAX_ARTICLES = 10
VALID = timedelta(days=3)  # A report speaks for the team's matches of the next three days.
TOPIC = re.compile(r"프로농구|KBL|V-?리그|프로배구|KOVO")
NAME = r"(?<![가-힣])([가-힣]{2,5}?)"
ROLE = r"(?:(?:주전|신인|외국선수|외국인|아시아쿼터|가드|포워드|센터|슈터|세터|리베로|미들 ?블로커|아포짓|선수) )*"
OUT = r"(?:결장|이탈|빠졌|빠진|빠지|나서지 못|출전하지 못|출전이 어렵|못 뛴)"
CAUSE = r"(?:부상|염좌|수술|통증|감기|독감|질병|사정|파열|골절|손상|증세)\S* (?:\S+ )?"
PATTERNS = [
    re.compile(rf"(?:{NAME}(?:과|와|,) )?{ROLE}{NAME}(?:이|가|은|는|의 경우|마저|까지) (?:[^\s,.]+ ){{0,5}}?{OUT}"),
    re.compile(rf"{CAUSE}(?:결장한|이탈한|빠진|빠졌던) {ROLE}{NAME}(?:의|에|이|가|은|는|을|를)(?= )"),
    re.compile(rf"{NAME}의 (?:부상 )?(?:공백|결장|이탈)"),
]
# A losing streak, a return, an old match or a short spell on the bench is not an absence.
NOT_NOW = re.compile(r"(?:연패|위기|늪|부진|침체)\S* (?:\S+ )?빠|복귀|돌아온|돌아왔|동행|지난달|지난 시즌|개막전|잠시|쿼터|세트")
PREGAME = re.compile(r"상대한다|맞대결을 펼친다|맞대결이 열린다|경기를 치른다|열리는|격돌한다|노린다|승리할 수 있을까")
PARTICLE = re.compile(r"(?:에서|에게|으로|까지|부터|처럼|에는)$")
WORDS = set("선수 선수들 주전 주전들 에이스 감독 상대 상대는 부상 부상자 전력 자원 외국선수 외국인 용병 신인 센터 가드 포워드 세터 "
            "경기 오늘 이날 최근 현재 당분간 여전히 팀 우리 그 이들 모두 공격 수비 라인 핵심 주축 주포 상황 문제 명단 엔트리 국내 "
            "벤치 토종 옵션 전체 일부 다수 누군 본인 자신 하나 둘 셋 한명 두명 결장자 훈련 출전 시간 컨디션 이번 다른 같은".split())


def _sentences(text):
    return [part.strip() for part in re.split(r"(?<=[다요]\.)|(?<=[.?!][\"”])", text) if part.strip()]


def _teams(text, league):
    # "24일 수원 KT전에서는" and "KT와의 경기" name the opponent of the day, not whose player is out.
    text = re.sub(r"[A-Za-z가-힣]+(?:전(?:에서는|에서|에는|에|을|부터|은|까지)?(?=[ ,.])|[와과]의(?= ))", " ", text)
    return {team for team, alias in TEAMS[league].items() if re.search(alias, text)}


def league_of(text):
    head = text[:500]
    if re.search("여자프로농구|WKBL", head):
        return "WKBL"
    if re.search("프로농구|KBL", head):
        return "KBL"
    if re.search(r"V-?리그|프로배구|KOVO", text):
        found = {league: sum(bool(re.search(alias, head)) for alias in TEAMS[league].values())
                 for league in ("KOVO남", "KOVO여")}
        best = max(found, key=found.get)
        if found[best] >= 2 and found[best] > min(found.values()):
            return best
    return None


def _players(pattern, sentence, aliases):
    """Names a pattern finds, reading on past a team or common noun standing where the player should."""
    start, found = 0, []
    while match := pattern.search(sentence, start):
        names = [name[:-1] if len(name) == 4 and name.endswith("이") else name for name in match.groups() if name]
        names = [name for name in names if name not in WORDS and not PARTICLE.search(name) and not re.search(aliases, name)]
        found += names
        start = match.end() if names else match.end(match.lastindex)
    return found


def absences(text):
    """(league, slip team, player) for each absence whose team is beyond doubt."""
    text = re.sub(r"\(([가-힣])\)(?=[가-힣])", r"\1", re.sub(r"\s+", " ", text))  # "(김)아무개" in quotes
    text = re.sub(r"\[[^\]]*기자\]|\([^)]*\)", " ", text)
    text = re.sub(r" +", " ", text).strip()
    league = league_of(text)
    if not league:
        return []
    aliases = "|".join(TEAMS[league].values())
    sentences = _sentences(text)
    lead = re.search(aliases, text[:200])
    own = _teams(lead[0], league) if lead and PREGAME.search(text[:500]) else set()
    found = []
    for sentence in sentences:
        if NOT_NOW.search(sentence):
            continue
        players = [name for pattern in PATTERNS for name in _players(pattern, sentence, aliases)]
        teams = _teams(sentence, league) or own
        if len(teams) == 1:
            found += [(league, next(iter(teams)), name) for name in players]
    return list(dict.fromkeys(found))


def read_feed(session, url):
    from bs4 import BeautifulSoup
    with session.get(url, timeout=(5, 12), stream=True, allow_redirects=False) as r:
        if r.status_code != 200 or "xml" not in r.headers.get("Content-Type", ""):
            raise ValueError("not_xml_200")
        data, started = bytearray(), time.monotonic()
        for part in r.iter_content(32768):
            data.extend(part)
            if len(data) > MAX_PAGE_BYTES or time.monotonic() - started > 20:
                raise ValueError("response_budget_exceeded")
    host, links = "https://" + url.split("/")[2], []
    for item in BeautifulSoup(bytes(data), "xml").select("item"):
        title, link, body = (item.find(tag).get_text(" ", strip=True) if item.find(tag) else "" for tag in ("title", "link", "description"))
        number = re.search(r"/news/articleView\.html\?idxno=(\d+)$", link)
        if number and "[포토]" not in title and TOPIC.search(title + body):
            links.append(f"{host}/news/articleView.html?idxno={number[1]}")
    return links


def parse(url, publisher, html, observed_at):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    meta, body = soup.select_one('meta[property="article:published_time"]'), soup.select_one("#article-view-content-div")
    if not meta or not body:
        raise ValueError("unknown_page")
    for tag in body(["script", "style", "figure"]):
        tag.decompose()
    published, observed = stamp(meta["content"]), stamp(observed_at)
    if not published <= observed:
        raise ValueError("future_article")
    return [{"event_type": "first_observed", "report_id": f"{url}#{team}:{player}", "publisher": publisher,
             "source_url": url, "league": league, "team": team, "player": player,
             "published_at": published.astimezone(timezone.utc).isoformat(), "observed_at": observed.isoformat()}
            for league, team, player in absences(body.get_text(" ", strip=True))]


def collect(db, session, fixtures=None):
    seen = list((db.get_document(INTAKE) or {}).get("seen", []))
    summary, found = {"written": 0, "read": 0, "errors": {}}, []
    for publisher, feed in FEEDS.items():
        try:
            found += [(publisher, url) for url in read_feed(session, feed)]
        except Exception as exc:  # One silent publisher must not hide the other.
            summary["errors"][publisher] = type(exc).__name__
    for publisher, url in [row for row in dict.fromkeys(found) if row[1] not in seen][:MAX_ARTICLES]:
        try:
            events = parse(url, publisher, fetch(session, url), datetime.now(timezone.utc).isoformat())
            summary["written"] += db.append_events(STREAM, events, identity_keys=("report_id",))
            summary["read"] += 1
        except ValueError as exc:
            summary["errors"][url.rsplit("=", 1)[1]] = str(exc)[:40]
        except Exception as exc:
            summary["errors"][url.rsplit("=", 1)[1]] = type(exc).__name__
            continue
        seen.append(url)
        time.sleep(1)
    observed = datetime.now(timezone.utc).isoformat()
    db.put_document(INTAKE, dict(summary, seen=seen[-400:], observed_at=observed), generated_at=observed)
    return summary


def _same(tracked, reported):
    return tracked == reported or reported in tracked.split() or tracked.replace(" ", "") == reported


def attach(document, rows, tracker=None, now=None):
    """List reported absences on each upcoming match card. Returns how many cards changed.

    The tracker says who is out now, so its word on a player beats an older article.
    """
    now = now or datetime.now(timezone.utc)
    rows, changed = sorted(rows, key=lambda row: row["published_at"]), 0
    for game in document.get("live") or []:
        if game.get("league") not in TEAMS:
            continue
        try:
            start = kickoff(game)
        except (KeyError, TypeError, ValueError):
            continue
        tracked, latest = for_game(tracker, game, now) or [], {}
        for row in rows:
            published = datetime.fromisoformat(row["published_at"])
            if row["league"] == game["league"] and row["team"] in (game["home"], game["away"]) and published < start <= published + VALID:
                if any(item["team"] == row["team"] and _same(item["player"], row["player"]) for item in tracked):
                    continue
                latest[row["team"], row["player"]] = {
                    **{key: row[key] for key in ("team", "player", "publisher")}, "status": "결장", "url": row["source_url"],
                    "at": published.astimezone(KST).strftime("%m.%d %H:%M")}
        value = [item for item in tracked if item["status"] != "복귀"] + list(latest.values())[-8:]
        if (game.get("absences") or []) != value:
            game["absences"] = value
            changed += 1
    return changed


def attach_recent(document):
    """Fail-open: a missing or unreadable report never holds back recommendations."""
    from runtime_db import RuntimeDatabase, database_enabled
    if not database_enabled():
        return 0
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        db = RuntimeDatabase()
        return attach(document, list(db.iter_events(STREAM, since=since)), db.get_document(CURRENT))
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return 0
