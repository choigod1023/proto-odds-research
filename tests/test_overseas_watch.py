from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import overseas_watch as watch


def fixture(*prices):
    odds = "".join(f'<td data-odd="{price}"></td>' for price in prices)
    return ('<tr><td><a class="in-match"><span>Home</span> - Away</a></td>'
            f'<td class="no-wrap">19:00</td>{odds}</tr>')


def test_football_home_draw_away():
    assert watch.parse_fixtures(fixture(2, 3.25, 4)) == [{
        "home_en": "Home", "away_en": "Away", "kickoff": "19:00", "odds": [2, 3.25, 4],
    }]
    assert not watch.parse_fixtures(fixture(2, "", 4), ways=3)


def test_poll_uses_only_complete_markets_for_each_sport(monkeypatch):
    football = {"K리그1", "EPL", "라리가", "세리에A", "분데스리", "프리그1"}
    other = {"KBO", "MLB", "NPB", "NBA", "KBL", "KOVO남", "KOVO여"}
    assert set(watch.SOURCES) == football | other
    html = fixture(2, 3.25, 4) + fixture(1.8, 2.1)
    session = SimpleNamespace(get=lambda url, timeout: SimpleNamespace(status_code=200, text=html))
    saved = []
    monkeypatch.setattr(watch, "GAP", 0)
    monkeypatch.setattr(watch, "_append", saved.extend)
    assert watch.poll(session) == 13
    assert {r["league"] for r in saved if r["odds"] == "2.00,3.25,4.00"} == football
    assert {r["league"] for r in saved if r["odds"] == "1.80,2.10"} == other
    assert next(r["overround"] for r in saved if r["league"] == "EPL") == "1.05769"
