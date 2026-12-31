"""Bounded public-page intake. Only LIVE observation proves pregame availability.

No historical backfill, network access in inference, fuzzy team matching, or
invented probabilities. Editorial publishers count as ONE voter, not people.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import json
import re
import time
from urllib.parse import urljoin, urlsplit

import requests

SOURCE = "public_fullgame_vote_v1"
KST = timezone(timedelta(hours=9))
HOSTS = {"pick79.com", "www.goli.tv"}
MAX_PAGE_BYTES = 12_000_000  # The soccer listing alone passed 6.8 MB in December 2026.
LEAGUES = {"프리미어리그": "EPL", "리그앙": "프리그1", "리그1": "프리그1",
           "J리그1": "J1리그", "J리그2": "J2리그", "AFC 챔피언스리그": "ACLE",
           "AFC챔피언스리그2": "ACL2", "잉글랜드캐피털원컵": "잉리그컵",
           "V리그남": "KOVO남", "V리그여": "KOVO여",
           "한국남자배구": "KOVO남", "한국여자배구": "KOVO여"}
# Explicit league-scoped aliases only. Unknown names remain unmatched.
ALIASES = {
    "KBL": {"DB": "원주DB", "LG": "창원LG", "안양정관장": "안양정관", "KT": "KT소닉붐",
            "수원KT": "KT소닉붐", "한국가스공사": "한국가스", "대구한국가스공사": "한국가스",
            "현대모비스": "울산모비", "울산현대모비스": "울산모비", "울산모비스": "울산모비",
            "모비스": "울산모비", "부산KCC": "부산KCC"},
    "KBO": {"삼성라이온즈": "삼성", "삼성라이온스": "삼성", "KIA타이거즈": "KIA", "기아": "KIA",
            "LG트윈스": "LG", "SSG랜더스": "SSG", "두산베어스": "두산",
            "롯데자이언츠": "롯데", "한화이글스": "한화", "KT위즈": "KT",
            "NC다이노스": "NC", "키움히어로즈": "키움"},
    "NBA": dict(zip(
        "샬럿호네츠|워싱턴위저즈|클리블랜드캐벌리어스|미네소타팀버울브스|보스턴셀틱스|시카고불스|마이애미히트|댈러스매버릭스|밀워키벅스|인디애나페이서스|오클라호마시티썬더|피닉스선즈|휴스턴로키츠|애틀랜타호크스|유타재즈|멤피스그리즐리스|덴버너기츠|골든스테이트워리어스|LA레이커스|LA클리퍼스|브루클린네츠|뉴욕닉스|올랜도매직|토론토랩터스|필라델피아세븐티식서스|디트로이트피스턴스|새크라멘토킹스".split("|"),
        "샬럿호네 워싱위저 클리캐벌 미네울브 보스셀틱 시카불스 마이히트 댈러매버 밀워벅스 인디페이 오클썬더 피닉선즈 휴스로케 애틀호크 유타재즈 멤피그리 덴버너게 골든워리 LA레이커 LA클리퍼 브루네츠 뉴욕닉스 올랜매직 토론랩터 필라76s 디트피스 새크킹스".split())) | {
        "샌안토니오스퍼스": "샌안스퍼", "뉴올리언스펠리컨스": "뉴올펠리", "포틀랜드트레일블레이저스": "포틀트레",
        "멤피스그리즐리": "멤피그리", "필라델피아76ers": "필라76s", "디트로이트피스톤스": "디트피스"},
    "프리그1": {"파리생제르맹": "PSG", "올랭피크리옹": "리옹"},
    "ACLE": {"알아흘리": "알아흘사", "알사드": "알사드SC"},
    "ACL2": {"상하이": "상하선화", "상하이선화": "상하선화", "마치다": "마치다Z",
             "빠툼": "BG빠툼유", "애들레이드": "애들유나", "애들레이드유나이티드": "애들유나",
             "라이언시티": "라이언시"},
    "잉리그컵": {"에버튼": "에버턴", "뉴캐슬": "뉴캐슬U"},
    "세리에A": {"피오렌티나": "피오렌티", "프로시노네": "프로시노", "레체": "US레체"},
    "MLB": {"탬파베이레이스": "탬파레이", "밀워키브루어스": "밀워브루"},
    "KOVO컵남": {"현대캐피탈": "현대캐피", "KB손해보험": "KB손보", "OK저축은행": "OK금융"},
    "KOVO컵여": {"흥국생명": "흥국생명", "IBK기업은행": "IBK기업", "한국도로공사": "도로공사"},
    "KOVO남": {"현대캐피탈": "현대캐피", "KB손해보험": "KB손보", "OK저축은행": "OK저축",
              "OK금융그룹": "OK저축", "OK읏맨": "OK저축", "한국전력빅스톰": "한국전력",
              "한전": "한국전력", "삼성화재블루팡스": "삼성화재", "대한항공점보스": "대한항공",
              "우리카드우리WON": "우리카드"},
    "KOVO여": {"한국도로공사": "도로공사", "도로공사하이패스": "도로공사", "현대건설힐스테이트": "현대건설",
              "정관장": "대전정관", "정관장레드스파크스": "대전정관", "대전정관장": "대전정관",
              "흥국생명핑크스파이더스": "흥국생명", "IBK기업은행": "IBK기업",
              "IBK기업은행알토스": "IBK기업", "GS칼텍스서울KIXX": "GS칼텍스"},
}


def stamp(value):
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("timezone_required")
    return dt


def team(name, league):
    key = re.sub(r"\s+", "", str(name)).upper()
    aliases = {k.upper(): v.upper() for k, v in ALIASES.get(league, {}).items()}
    return aliases.get(key, key)


def kovo_league(home, away):
    """The site files men's and women's matches under one KOVO; the teams tell them apart."""
    found = [league for league in ("KOVO남", "KOVO여")
             if {team(home, league), team(away, league)} <= {name.upper() for name in ALIASES[league].values()}]
    return found[0] if len(found) == 1 else "KOVO"


def kickoff(game):
    m = re.fullmatch(r"(\d{2})\.(\d{2})\([^)]*\) (\d{2}):(\d{2})", game.get("date", ""))
    if not m:
        raise ValueError("unknown_kickoff")
    return datetime(int(game["year"]), *map(int, m.groups()), tzinfo=KST)


def fixture_key(game):
    return [game["sport"], game["league"], game["home"], game["away"], kickoff(game).isoformat()]


def upcoming_goli_fixture(title, fixtures, now):
    """Prioritize only an unambiguous listed fixture still before T-30."""
    title = re.sub(r"^\[스포츠분석\]\s*", "", title.strip())
    m = re.fullmatch(r"(.+?) 대 (.+?) (\S+) (\d{1,2})월\s*(\d{1,2})일 맞대결", title)
    if not m:
        return None
    league = LEAGUES.get(m[3], m[3])
    source = {team(m[1], league), team(m[2], league)}
    if len(source) != 2:
        return None
    matches = []
    for game in fixtures:
        try:
            start = kickoff(game)
            if (game["league"] == league and (start.month, start.day) == (int(m[4]), int(m[5]))
                    and {team(game["home"], league), team(game["away"], league)} == source):
                matches.append(start)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    if len(matches) != 1 or not now + timedelta(minutes=30) < matches[0] <= now + timedelta(days=3):
        return None
    return matches[0]


def safe_url(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc in HOSTS and bool(
        re.fullmatch(r"/posts/detail/[a-zA-Z0-9_-]+/?", p.path) if p.netloc == "pick79.com"
        else re.fullmatch(r"/board/analysis/\d+", p.path))


def goli_fullgame_choice(section, league, home=None, away=None):
    """Read only explicitly labelled full-game picks, rejecting ambiguity."""
    lines = [line.strip() for line in section.splitlines() if line.strip()]
    picks = []
    # Some pages put an unlabelled team selection first in the summary.
    # Accept it only when the whole line identifies a title team and result.
    if lines and home and away:
        first = re.fullmatch(r"(.+?)\s*(승리|승|패배|패)", lines[0])
        if first and team(first[1], league) in {team(home, league), team(away, league)}:
            picks.append(lines[0])
    for index, line in enumerate(lines):
        m = re.fullmatch(r"(?:\[승/무/패\]|승/무/패)\s*[:：]?\s*(.+)", line)
        if m:
            picks.append(m[1])
        if league in {"KBO", "MLB", "NPB"}:
            m = re.fullmatch(r"예상 승리팀\s*[:：]\s*(.+)", line)
            if m:
                picks.append(m[1] + " 승")
        if league in {"KBL", "WKBL", "NBA"} and re.fullmatch(r"(?:✔️?\s*)?승부 예측", line):
            if index + 1 < len(lines):
                picks.append(re.sub(r"\s*\(\d+순위 추천\)\s*$", "", lines[index + 1]))
    if len(picks) != 1:
        raise ValueError("ambiguous_pick")
    return picks[0]


def parse_page(url, html, observed_at):
    from bs4 import BeautifulSoup
    if not safe_url(url):
        raise ValueError("untrusted_url")
    observed = stamp(observed_at)
    soup = BeautifulSoup(html, "lxml")
    if urlsplit(url).netloc == "pick79.com":
        nodes = []
        for script in soup.select('script[type="application/ld+json"]'):
            obj = json.loads(script.get_text())
            nodes.extend(obj.get("@graph", [obj]) if isinstance(obj, dict) else [])
        events = [x for x in nodes if x.get("@type") == "SportsEvent"]
        articles = [x for x in nodes if x.get("@type") == "Article"]
        if len(events) != 1 or len(articles) != 1:
            raise ValueError("missing_event_metadata")
        event, article = events[0], articles[0]
        if event.get("eventStatus") != "https://schema.org/EventScheduled":
            raise ValueError("not_scheduled")
        home, away = event["homeTeam"]["name"], event["awayTeam"]["name"]
        league = LEAGUES.get(event["superEvent"]["name"], event["superEvent"]["name"])
        if league == "KOVO":
            league = kovo_league(home, away)
        scheduled = stamp(event["startDate"])
        blocks = [x for x in soup.select(".section-widget")
                  if x.select_one("h2") and x.select_one("h2").get_text(strip=True) == "추천 픽"]
        if len(blocks) != 1:
            raise ValueError("missing_explicit_pick")
        labels = blocks[0].find_all(string=lambda s: s and s.strip() == "승무패")
        if len(labels) != 1:
            raise ValueError("ambiguous_pick")
        choice = labels[0].parent.parent.parent.get_text(" ", strip=True)
        author = article.get("author", {}).get("name")
        # This site's JSON-LD datePublished equals kickoff, including future
        # times. Preserve it as a CLAIM, never as evidence of early publication.
        # A freshly downloaded page observed before T-30 is independent proof.
        publication = {"published_at": None, "reported_published_at": article.get("datePublished"),
                       "publication_time_quality": "unverified_source_claim"}
        sport = {"Soccer": "sc", "Football": "sc", "Baseball": "bs",
                 "Basketball": "bk", "Volleyball": "vl"}.get(event.get("sport"))
    else:
        title = soup.select_one("#page-heading")
        m = re.fullmatch(r"(.+?) 대 (.+?) (\S+) (\d{1,2})월\s*(\d{1,2})일 맞대결", title.get_text(strip=True) if title else "")
        if not m:
            raise ValueError("unknown_title")
        home, away, league = m[1], m[2], LEAGUES.get(m[3], m[3])
        author_node = soup.select_one(".writer_box ._userView")
        author = author_node.get_text(" ", strip=True) if author_node else None
        stats = soup.select_one(".view_stat")
        date = re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", stats.get_text() if stats else "")
        if not date:
            raise ValueError("missing_publication")
        published = datetime.fromisoformat(date[0]).replace(tzinfo=KST)
        if published > observed:
            raise ValueError("future_publication")
        publication = {"published_at": published.isoformat(), "publication_time_quality": "source_claim"}
        body = soup.select_one("#partner_content")
        # "칼초" alone is not a team identity. One observed source title uses
        # it for Lecce; accept that title only when the same article has both
        # exact, separate team headings before its result section.
        if league == "세리에A" and home == "프로시노네" and away == "칼초" and body:
            headings = [p.get_text(" ", strip=True) for p in body.select("p")]
            try:
                first, second, result = (headings.index(name) for name in ("프로시노네", "레체", "결과 예측"))
                if first < second < result and headings.count("레체") == 1:
                    away = "레체"
            except ValueError:
                pass
        text = body.get_text("\n", strip=True) if body else ""
        # Never mix first-half and full-game recommendations.
        section = text.split("베팅 요약 및 추천")
        if len(section) != 2:
            raise ValueError("missing_fullgame_section")
        section = re.split("전반전|글로벌 주요", section[1])[0]
        choice = goli_fullgame_choice(section, league, home, away)
        scheduled = None
        sport = "bs" if league in {"MLB", "KBO", "NPB"} else "bk" if league in {"NBA", "KBL", "WKBL"} else "vl" if "KOVO" in league or "V리그" in league else "sc"
        publication.update(month=int(m[4]), day=int(m[5]))
    if not author or sport not in {"sc", "bs", "bk", "vl"}:
        raise ValueError("missing_author_or_sport")
    choice = re.sub(r"^승무패\s*", "", choice).strip()
    if choice in {"무", "무승부"}:
        selected = "draw"
    else:
        pick = re.fullmatch(r"(.+?)\s*(승리|승|패배|패)", choice)
        if not pick:
            raise ValueError("not_explicit_winner")
        sides = {team(home, league): "home", team(away, league): "away"}
        selected = sides.get(team(pick[1], league))
        if not selected:
            raise ValueError("unknown_selection_team")
        if pick[2] in {"패", "패배"}:
            # In 3-way soccer 'home loses' means away wins, not draw.
            selected = "away" if selected == "home" else "home"
    return dict(source=SOURCE, source_url=url.split("?")[0].rstrip("/"), author=author,
                sport=sport, league=league, home=home, away=away, selected=selected, selection_text=choice[:200],
                kickoff=scheduled.isoformat() if scheduled else None,
                observed_at=observed.isoformat(), content_hash=hashlib.sha256(html.encode()).hexdigest(),
                **publication)


def match_vote(article, fixtures):
    observed = stamp(article["observed_at"])
    matches = []
    for game in fixtures:
        try:
            start = kickoff(game)
            if game["sport"] != article["sport"] or game["league"] != article["league"]:
                continue
            names = [team(game[s], game["league"]) for s in ("home", "away")]
            source_names = [team(article[s], game["league"]) for s in ("home", "away")]
            if len(set(names)) != 2 or set(names) != set(source_names):
                continue
            if article.get("kickoff"):
                if abs((start-stamp(article["kickoff"])).total_seconds()) > 600:
                    continue
            elif (start.month, start.day) != (article["month"], article["day"]):
                continue
            # Include all same-day fixtures when checking ambiguity (doubleheaders).
            matches.append((game, start, names, source_names))
        except (KeyError, TypeError, ValueError):
            continue
    if len(matches) != 1:
        raise ValueError("unmatched_or_ambiguous_fixture")
    game, start, names, source_names = matches[0]
    if article.get("published_at") and not start-timedelta(days=3) <= stamp(article["published_at"]) <= observed:
        raise ValueError("stale_publication")
    if not start-timedelta(days=3) <= observed <= start-timedelta(minutes=30):
        raise ValueError("outside_pregame_window")
    chosen = article["selected"]
    side = "무" if chosen == "draw" else "홈" if source_names[0 if chosen == "home" else 1] == names[0] else "원정"
    if side == "무" and game["sport"] != "sc":
        raise ValueError("unsupported_draw")
    key = fixture_key(game)
    voter = urlsplit(article["source_url"]).netloc + ":" + article["author"]
    identity = hashlib.sha256(json.dumps([key, voter, article["source_url"]], ensure_ascii=False).encode()).hexdigest()
    return dict(article, fixture=key, side=side, voter=voter, pick_id=identity,
                event_type="first_observed", eligible_pre_event=True,
                market_type="full_game_winner", provenance="live_http_observation")


def read_fixtures(db):
    # Project only identity fields. Do not decode the multi-MB picks artifact.
    keys = ("sport", "league", "home", "away", "year", "date")
    projection = ",".join(f"'{k}',json_extract(g.value,'$.{k}')" for k in keys)
    with db.connect() as conn:
        rows = conn.execute(f"SELECT json_object({projection}) FROM artifacts a, json_each(a.payload_json,'$.live') g WHERE a.name='picks_v2' AND g.type='object'")
        return [json.loads(r[0]) for r in rows]


def fetch(session, url):
    # Bounded body, time and host; redirects never escape the public allowlist.
    with session.get(url, timeout=(5, 12), stream=True, allow_redirects=False) as r:
        r.raise_for_status()
        if r.status_code != 200 or "text/html" not in r.headers.get("Content-Type", ""):
            raise ValueError("not_html_200")
        data = bytearray()
        start = time.monotonic()
        for part in r.iter_content(32768):
            data.extend(part)
            if len(data) > MAX_PAGE_BYTES or time.monotonic()-start > 20:
                raise ValueError("response_budget_exceeded")
        return data.decode("utf-8")


def collect(db, session):
    from bs4 import BeautifulSoup, SoupStrainer
    from public_market_observations import safe_reference_url, parse_reference_events
    started = time.monotonic()
    def progress(stage):
        print(f"public_tipster_intake stage={stage} elapsed={time.monotonic()-started:.1f}s", flush=True)
    progress("fixtures_start")
    fixtures = read_fixtures(db)
    progress(f"fixtures_ready:{len(fixtures)}")
    now = datetime.now(timezone.utc)
    summary = {"observed_at": now.isoformat(), "source": SOURCE, "written": 0, "parsed": 0,
               "market_candidates_written": 0,
               "reference_observations_written": 0,
               "sports": {}, "errors": {}, "rejected": {}}
    counts, rejects, sports = Counter(), Counter(), Counter()
    links = []
    # Interleave sports so a busy NBA day cannot starve volleyball/baseball.
    groups = []
    latest_links = []
    goli_titles = {}
    newest = {}
    today = now.astimezone(KST).date().isoformat()
    for category in ("soccer", "baseball", "basketball", "volleyball"):
        url = f"https://pick79.com/posts/{category}/"
        progress(f"listing:{category}")
        try:
            soup = BeautifulSoup(fetch(session, url), "lxml", parse_only=SoupStrainer("a"))
            found = list(dict.fromkeys(urljoin(url, a["href"]).rstrip("/")+"/"
                         for a in soup.select('a[href*="/posts/detail/"]')))
            # Links carry the match date. Months of finished matches share the page, so
            # spend the budget on matches still ahead and report how old the site is.
            dates = {link: re.search(r"-(20\d\d-\d\d-\d\d)-", link) for link in found}
            if any(dates.values()):
                newest[category] = max(m[1] for m in dates.values() if m)
                found = [link for link in found if not dates[link] or dates[link][1] >= today]
                if not found:
                    counts[category+":no_upcoming_match"] += 1
                    continue
            groups.append(found[:12])
            latest_links.extend(found[:1])
            if not found:
                counts[category+":empty_listing"] += 1
        except (requests.RequestException, ValueError, UnicodeError) as exc:
            counts[category+":"+type(exc).__name__] += 1
    for i in range(12):
        links.extend(g[i] for g in groups if len(g) > i)
    soup = None
    try:
        progress("listing:goli")
        url = "https://www.goli.tv/board/analysis"
        soup = BeautifulSoup(fetch(session, url), "lxml", parse_only=SoupStrainer("a"))
        found = list(dict.fromkeys(urljoin(url, a["href"]).split("?")[0]
                     for a in soup.select('a[href*="/board/analysis/"]')))
        for a in soup.select('a[href*="/board/analysis/"]'):
            link = urljoin(url, a["href"]).split("?")[0]
            title = a.get_text(" ", strip=True)
            start = upcoming_goli_fixture(title, fixtures, now)
            if start is not None:
                goli_titles[link] = start
        links.extend(found)
        latest_links.extend(found[:1])
    except (requests.RequestException, ValueError, UnicodeError) as exc:
        counts["goli:"+type(exc).__name__] += 1
    # Reference discovery survives an analysis listing outage. Keep a bounded
    # rotating tail so an unsupported newest article cannot starve valid posts.
    def reference_links_in(listing, base):
        if listing is None:
            return []
        return list(dict.fromkeys(urljoin(base,a["href"]).split("?")[0]
            for a in listing.select('a[href*="/board/free/"]')
            if re.search(r"\d{1,2}월\s*\d{1,2}일",a.get_text(" ",strip=True))
            and "픽" in a.get_text(" ",strip=True)
            and safe_reference_url(urljoin(base,a["href"]).split("?")[0])))[:12]
    reference_links = reference_links_in(soup, "https://www.goli.tv/board/analysis")
    if not reference_links:
        reference_listing="https://www.goli.tv/board/free"
        try:
            ref_soup=BeautifulSoup(fetch(session,reference_listing),"lxml",parse_only=SoupStrainer("a"))
            reference_links=reference_links_in(ref_soup,reference_listing)
        except (requests.RequestException,ValueError,UnicodeError) as exc:
            counts["goli_reference_listing:"+type(exc).__name__]+=1
    links.extend(reference_links);latest_links.extend(reference_links[:1])
    # A rotating cursor prevents permanent starvation with a bounded workload.
    state = db.get_document("public_tipster_intake") or {}
    links = list(dict.fromkeys(u for u in links if safe_url(u) or safe_reference_url(u)))
    # Check each listing's latest article on every poll, still within the same
    # 16-body request budget. Rotate the remainder so older evidence also gets
    # checked; a cursor near the end must not delay today's first article.
    latest_links = list(dict.fromkeys(u for u in latest_links if safe_url(u) or safe_reference_url(u)))
    latest_set = set(latest_links)
    # Reserve at most four slots for uniquely identified upcoming fixtures.
    # Keep latest checks and a rotating share so no source is permanently starved.
    priority = sorted((u for u in links if u not in latest_set and u in goli_titles),
                      key=lambda u: (goli_titles[u], u))[:4]
    rotating = [u for u in links if u not in latest_set and u not in priority]
    cursor = int(state.get("cursor", 0)) % max(1, len(rotating))
    rotated = (rotating[cursor:]+rotating[:cursor])[:16-len(latest_links)-len(priority)]
    candidates = (latest_links + priority + rotated)[:16]
    for index, url in enumerate(candidates):
        progress(f"article:{index+1}/{len(candidates)}")
        try:
            html = fetch(session, url)
            if safe_reference_url(url):
                references=parse_reference_events(url,html,datetime.now(timezone.utc).isoformat(),fixtures)
                summary["reference_observations_written"] += db.append_events(
                    "public_tipster_market_observations",references,identity_keys=("source","pick_id")) if references else 0
                progress(f"reference_observations:{len(references)}")
                continue
            # Timestamp AFTER receiving bytes, never before a slow HTTP request.
            row = parse_page(url, html, datetime.now(timezone.utc).isoformat())
            summary["parsed"] += 1
            event = match_vote(row, fixtures)
            summary["written"] += db.append_events("public_tipster_votes", [event], identity_keys=("source", "pick_id"))
            # Reuse exactly these received bytes and timestamp: no extra HTTP
            # poll and no change to the winner-only operating electorate.
            from public_tipster_market_candidates import candidate_events
            try:
                extra = candidate_events(event, url, html)
                summary["market_candidates_written"] += db.append_events(
                    "public_tipster_votes", extra, identity_keys=("source", "pick_id")) if extra else 0
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                rejects["market_candidates:"+type(exc).__name__] += 1
            sports[event["sport"]] += 1
            progress(f"matched:{event['sport']}")
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
            rejects[str(exc) if isinstance(exc, ValueError) else type(exc).__name__] += 1
        time.sleep(.25)
    summary.update(cursor=(cursor+len(rotated)) % max(1, len(rotating)),
                   newest_match_dates=newest,
                   candidates=len(candidates), discovered=len(links), errors=dict(counts),
                   rejected=dict(rejects), sports=dict(sports))
    summary["status"] = "matched" if sports else "references_only" if summary["reference_observations_written"] else "no_eligible_votes"
    db.put_document("public_tipster_intake", summary, generated_at=summary["observed_at"])
    progress("complete")
    return summary


def main():
    from runtime_db import RuntimeDatabase, database_enabled
    if not database_enabled():
        raise RuntimeError("Runtime database required; no fake local production intake")
    with requests.Session() as session:
        session.headers["User-Agent"] = "proto-odds-research/1.0 public-page-collector"
        db = RuntimeDatabase()
        summary = collect(db, session)
        previews_ok = False
        for name in ("absence_news", "absence_tracker", "starter_out", "futurepick_previews", "absence_effect", "signal_watch"):
            try:
                previews = importlib.import_module(name).collect(db, session, read_fixtures(db))
                # Scoring reads only our own records, so it says nothing about the sources.
                previews_ok = previews_ok or (name not in ("absence_effect", "signal_watch") and not previews["errors"])
                print(json.dumps({name: previews}, ensure_ascii=False), flush=True)
            except Exception as exc:  # Reference-only source: never fail the electorate's intake.
                print(f"{name} failed: {type(exc).__name__}", flush=True)
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    # A stalled tipster site must not block publishing what the other source found.
    return 1 if summary["errors"] and not summary["parsed"] and not previews_ok else 0


if __name__ == "__main__":
    raise SystemExit(main())
