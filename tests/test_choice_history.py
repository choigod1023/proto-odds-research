from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from choice_history import capture, performance
from runtime_db import RuntimeDatabase

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 24, 8, tzinfo=KST)


def pick(no, hour=12, odds=1.2, **changes):
    return {"event_key": str(no), "home": f"H{no}", "away": f"A{no}", "match": f"H{no} vs A{no}",
            "sport": "bk", "league": "NBA", "date": "12.24(목)", "round": 152, "game_no": str(no),
            "market": "승패", "market_label": "", "sel": "홈", "odds": odds, "n_way": 2,
            "market_prob": .8, "kickoff_at": f"2026-12-24T{hour:02d}:00:00+09:00", **changes}


def payload(now, hit=None, loss=None):
    choice = lambda picks: {"picks": picks, "legs": len(picks), "market_hit_prob": .8} if picks else None
    return {"generated_at": now.isoformat(), "source_generated_at": now.isoformat(),
            "hit_choice": choice(hit), "loss_choice": choice(loss)}


def odds(**results):
    rows = {}
    for key, result in results.items():
        p = pick(key[1:])
        rows[key[1:]] = {k: p[k] for k in ("home", "away", "date", "market", "n_way", "game_no")}
        rows[key[1:]].update(label="", result=result)
    return {"markets": {"152": rows}}


def test_last_choice_before_lock_is_frozen_for_the_day():
    h = capture(payload(NOW, [pick(1)]), {}, {}, NOW)
    assert performance(h, NOW)["hit"]["recorded"] == 0
    later = NOW + timedelta(hours=3)
    h = capture(payload(later, [pick(2)]), {"choice_history": h}, {}, later)
    locked = NOW.replace(hour=11, minute=30)
    h = capture(payload(locked, [pick(3, 19)]), {"choice_history": h}, {}, locked)
    assert [p["game_no"] for p in h["hit"]["2026-12-24"]["picks"]] == ["2"]
    assert performance(h, locked)["hit"]["recorded"] == 1


def test_late_or_stale_choice_is_not_recorded():
    late = NOW.replace(hour=11, minute=30)
    assert capture(payload(late, [pick(1)]), {}, {}, late)["hit"] == {}
    old = payload(NOW - timedelta(minutes=16), [pick(1)])
    assert capture(old, {}, {}, NOW)["hit"] == {}
    assert capture({**payload(NOW, [pick(1)]), "choice_history": {"hit": {"x": 1}}}, {}, {}, NOW)["hit"].keys() == {"2026-12-24"}


def settled(results, picks=None):
    h = capture(payload(NOW, picks or [pick(1, odds=1.25), pick(2, odds=1.15)]), {}, {}, NOW)
    end = NOW.replace(hour=20)
    h = capture(payload(end), {"choice_history": h}, odds(**results), end)
    return performance(h, end)["hit"], h


def test_two_leg_settlement_and_void():
    p, _ = settled({"g1": "홈승", "g2": "홈승"})
    assert (p["hits"], p["hit_rate"], p["roi"]) == (1, 1, .43)  # 1.4375 -> 1.43
    p, _ = settled({"g1": "홈승", "g2": "취소"})
    assert (p["hits"], p["roi"]) == (1, .25)
    p, _ = settled({"g1": "취소", "g2": "취소"})
    assert (p["voids"], p["hit_rate"], p["roi"]) == (1, None, 0)
    p, _ = settled({"g1": "홈패", "g2": "경기전"})
    assert (p["misses"], p["roi"], p["pending"]) == (1, -1, 0)
    p, h = settled({"g1": "홈승", "g2": "경기전"})
    assert (p["settled"], p["pending"], p["roi"]) == (0, 1, None)
    # 회차가 원천에서 사라져도 확정된 결과는 남는다.
    end = NOW + timedelta(days=9)
    _, done = settled({"g1": "홈승", "g2": "홈승"})
    assert performance(capture(payload(end), {"choice_history": done}, {}, end), end)["hit"]["hits"] == 1


def test_database_keeps_history_and_publishes_only_performance(tmp_path):
    db = RuntimeDatabase(tmp_path / "x.sqlite")
    now = datetime.now(timezone.utc)
    kickoff = (now + timedelta(hours=2)).isoformat()
    row = [pick(1, kickoff_at=kickoff)]
    db.store_artifact("today_combo", {**payload(now, row, row), "candidates": []})
    db.store_artifact("today_combo", {**payload(datetime.now(timezone.utc)), "candidates": []})
    saved, summary = db.get_artifact("today_combo"), db.get_artifact("today_combo_summary")
    assert len(saved["choice_history"]["hit"]) == len(saved["choice_history"]["loss"]) == 1
    assert "choice_history" not in summary
    assert summary["choice_performance"]["hit"]["recorded"] == 0


def test_same_ticket_days_are_counted():
    h = capture(payload(NOW, [pick(1), pick(2)], [pick(2), pick(1)]), {}, {}, NOW)
    assert performance(h, NOW.replace(hour=13))["same_days"] == 1


def test_new_arms_are_recorded_without_touching_saved_tickets():
    old = capture(payload(NOW, [pick(1)], [pick(1)]), {}, {}, NOW)
    saved = {arm: old[arm] for arm in ("hit", "loss")}
    later = NOW.replace(hour=11, minute=45)
    extra = {field: {"picks": [pick(5, 19, market=market)], "legs": 1, "market_hit_prob": .5}
             for field, market in (("handicap_choice", "핸디캡"), ("totals_choice", "언더오버"))}
    h = capture({**payload(later), **extra}, {"choice_history": saved}, {}, later)
    assert {arm: h[arm] for arm in saved} == saved
    assert h["handicap"]["2026-12-24"]["picks"][0]["market"] == "핸디캡"
    assert performance(h, NOW.replace(hour=19))["totals"]["pending"] == 1
    assert performance(h, NOW.replace(hour=19))["challenge"]["recorded"] == 0
