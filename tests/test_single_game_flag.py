"""한경기구매(단폴) 지정이 HTML → GameRow → picks_v2 → loss_choice 로 이어지는지."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from generate_v2 import _carry_single_eligible  # noqa: E402
from wisetoto import GameRow, parse_rows        # noqa: E402
from src import today_combo                     # noqa: E402


def _row(no: str, a11: str) -> str:
    return f"""
    <ul>
      <li class="a1">{no}</li>
      <li class="a2">12.16(수) 10:00</li>
      <li class="a3 bk"></li>
      <li class="a4">NBA</li>
      <li class="hm"></li>
      <li class="a6"><span class="tn">클리캐벌</span></li>
      <li class="a7">:</li>
      <li class="a8"><span class="tnb">샌안스퍼</span></li>
      <li class="a9"><span class="pt">2.15</span></li>
      <li class="a9">-</li>
      <li class="a9"><span class="pt">1.49</span></li>
      <li>경기전</li>
      <li class="a11">{a11}</li>
    </ul>"""


SSP = ('<span class="ssp" onmouseover="msgset_list(\'한경기, 조합 구매 가능\');"></span>')
BC = ('<span class="bc" onMouseOver="msgset_list(\'-1차-<br/>승 (기존) 2.60 배 → '
      '(변경) 2.34 배\');"></span>')
GN = ('<span class="gn" onMouseOver="msgset_list(\'중립경기 [아흐메드빈알리스타디움]\');">'
      '</span>')

HTML = ('<div class="gameinfo">'
        + _row("9189", SSP + BC)      # 한경기 지정 + 배당 변경 이력
        + _row("9190", BC)            # 배당 변경 이력만
        + _row("9191", GN)            # 중립경기 표시만
        + _row("9192", "")            # 아무 표시 없음
        + "</div>")


def test_parse_rows_marks_only_single_game_tooltip():
    rows = parse_rows(HTML, 2026, 149)
    assert [r.game_no for r in rows] == ["9189", "9190", "9191", "9192"]
    assert {r.game_no: r.single_eligible for r in rows} == {
        "9189": True, "9190": False, "9191": False, "9192": False}
    # 다른 필드 파싱은 그대로다.
    assert rows[0].odds == [2.15, 1.49] and rows[0].result == "경기전"


def test_gamerow_default_keeps_old_constructors():
    row = GameRow(2026, 1, "1", "", "bk", "", "hm", "", "", "", "", [2.0, 2.0], "", False)
    assert row.single_eligible is False


def test_flag_reaches_generate_v2_game_dict():
    rows = parse_rows(HTML, 2026, 149)
    game: dict = {"options": []}
    assert _carry_single_eligible(game, rows[1]) is False
    assert game["single_eligible"] is False
    assert _carry_single_eligible(game, rows[0]) is True
    assert game["single_eligible"] is True
    # 같은 경기의 지정 안 된 마켓이 뒤에 와도 경기 단위 값은 유지된다.
    assert _carry_single_eligible(game, rows[2]) is False
    assert game["single_eligible"] is True

    class Legacy:   # 필드가 없는 옛 행 객체
        pass

    fresh: dict = {}
    assert _carry_single_eligible(fresh, Legacy()) is False
    assert fresh["single_eligible"] is False


GRADES = {"odds_bins": [{"bin": "1.0-1.3", "roi": -0.09},
                        {"bin": "1.3-1.5", "roi": -0.10},
                        {"bin": "1.5-1.8", "roi": -0.11}]}


def _offer(event: str, odds: float, single: bool) -> dict:
    return {"event_key": event, "round": 149, "game_no": event, "market": "승패",
            "n_way": 2, "odds": odds, "is_market_favorite": True, "market_gap": 0.2, "market_prob": 0.6,
            "single_eligible": single}


def test_loss_choice_picks_single_when_one_eligible_row_exists():
    offers = [_offer("A", 1.20, False), _offer("B", 1.25, False),
              _offer("C", 1.45, True)]
    choice = today_combo.loss_choice(offers, GRADES)
    assert choice["legs"] == 1
    assert [p["game_no"] for p in choice["picks"]] == ["C"]
    # 지정 경기가 없으면 같은 회차 2폴로 간다.
    choice = today_combo.loss_choice([dict(o, single_eligible=False) for o in offers], GRADES)
    assert choice["legs"] == 2
