"""화면에 보여 주는 선택을 종류마다 하루 한 장씩 경기 전에 저장하고 공식 결과로 정산한다."""
from copy import deepcopy
from datetime import timedelta
import math

from recommendation_history import KST, number, settle_history, stamp

ARMS = {"hit": "hit_choice", "loss": "loss_choice", "handicap": "handicap_choice",
        "totals": "totals_choice", "challenge": "challenge_choice"}
LOCK = timedelta(minutes=30)
MAX_SOURCE_AGE = timedelta(minutes=15)
RECENT = 10
PICK_FIELDS = ("event_key", "home", "away", "match", "sport", "league", "date", "round", "game_no",
               "market", "market_label", "sel", "odds", "kickoff_at", "n_way", "market_prob",
               "historical_roi")


def _first_kickoff(picks):
    times = [stamp(pick.get("kickoff_at")) for pick in picks or []]
    return min(times) if times and all(times) else None


def _ticket(choice, now):
    """아직 저장할 수 있는 선택이면 (한국 날짜, 저장할 표)를 돌려준다."""
    picks = (choice or {}).get("picks") or []
    first = _first_kickoff(picks)
    if (len(picks) not in (1, 2) or first is None or now >= first - LOCK
            or any(number(pick.get("odds")) <= 1 for pick in picks)):
        return None
    return first.astimezone(KST).date().isoformat(), {
        "recorded_at": now.isoformat(), "first_kickoff_at": first.isoformat(),
        "market_hit_prob": choice.get("market_hit_prob"),
        "picks": [{key: pick.get(key) for key in PICK_FIELDS} for pick in picks]}


def _settle(ticket, odds, now):
    settle_history({str(i): pick for i, pick in enumerate(ticket["picks"])}, odds, now)
    results = [pick.get("result") for pick in ticket["picks"]]
    # 한 경기라도 틀리면 확정이다. 무효 경기는 배당 1.0으로 계산한다.
    if "miss" in results:
        ticket.update(result="miss", profit=-1.0)
    elif all(result in ("hit", "void") for result in results):
        if "hit" not in results:
            ticket.update(result="void", profit=0.0)
        else:
            price = math.prod(number(p["odds"]) for p in ticket["picks"] if p["result"] == "hit")
            ticket.update(result="hit", profit=round(math.floor(price * 100 + 1e-6) / 100 - 1, 4))
    else:
        ticket.pop("result", None)
        ticket.pop("profit", None)


def capture(payload, previous, odds, now):
    """날짜마다 첫 경기 30분 전의 마지막 선택을 고정한다. 이후 선택은 넣지 않는다."""
    history = deepcopy((previous or {}).get("choice_history") or {})
    times = [stamp(payload.get(key)) for key in ("generated_at", "source_generated_at")]
    fresh = all(t and timedelta(0) <= now - t <= MAX_SOURCE_AGE for t in times)
    for arm, field in ARMS.items():
        tickets = history.setdefault(arm, {})
        candidate = _ticket(payload.get(field), now) if fresh else None
        if candidate:
            day, ticket = candidate
            saved = tickets.get(day)
            if saved is None or now < stamp(saved["first_kickoff_at"]) - LOCK:
                tickets[day] = ticket
        for ticket in tickets.values():
            _settle(ticket, odds, now)
    return history


def _key(ticket):
    return sorted((str(p.get("round")), str(p.get("game_no")), str(p.get("sel"))) for p in ticket["picks"])


def performance(history, now):
    """확정된 표만 센다. 아직 바뀔 수 있는 표는 기록 수에 넣지 않는다."""
    locked = {arm: {day: t for day, t in (history.get(arm) or {}).items()
                    if now >= stamp(t["first_kickoff_at"]) - LOCK} for arm in ARMS}
    result = {}
    for arm, tickets in locked.items():
        done = [t for t in tickets.values() if t.get("result")]
        hits, misses, voids = (sum(t["result"] == r for t in done) for r in ("hit", "miss", "void"))
        profit = sum(t["profit"] for t in done)
        result[arm] = {
            "recorded": len(tickets), "settled": len(done), "pending": len(tickets) - len(done),
            "hits": hits, "misses": misses, "voids": voids,
            "hit_rate": round(hits / (hits + misses), 4) if hits + misses else None,
            "profit_units": round(profit, 4), "roi": round(profit / len(done), 4) if done else None,
            "since": min(tickets, default=None),
            "recent": [{"day": day, "result": t.get("result"), "profit": t.get("profit"),
                        "picks": [{k: p.get(k) for k in ("match", "market", "market_label", "sel", "odds", "result")}
                                  for p in t["picks"]]}
                       for day, t in sorted(tickets.items(), reverse=True)[:RECENT]]}
    shared = locked["hit"].keys() & locked["loss"].keys()
    result["same_days"] = sum(_key(locked["hit"][d]) == _key(locked["loss"][d]) for d in shared)
    return result
