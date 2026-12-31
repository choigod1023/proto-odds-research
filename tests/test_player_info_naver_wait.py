from datetime import datetime, timedelta, timezone

import pytest
import requests
from requests.adapters import HTTPAdapter

import player_info

URL = player_info.NAVER_URL + "schedule/games"
NOW = datetime(2026, 12, 31, 13, 0, tzinfo=timezone.utc)


def _answer(monkeypatch, *outcomes):
    """차례로 예외를 내거나 그 상태 코드로 답한다. 마지막 값은 되풀이한다."""
    sent, queue = [], list(outcomes)

    def send(self, request, stream=False, **kwargs):
        sent.append(kwargs["timeout"])
        outcome = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(outcome, Exception):
            raise outcome
        response = requests.Response()
        response.status_code, response.request, response.url = outcome, request, request.url
        response._content = b"{}"
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    return sent


def _get(session):
    try:
        return session.get(URL, timeout=25).status_code
    except requests.RequestException:
        return None


def test_silent_naver_is_asked_twice_per_session(monkeypatch):
    sent = _answer(monkeypatch, requests.ReadTimeout("silent"))
    session = player_info._session()
    assert [_get(session) for _ in range(4)] == [None] * 4
    assert sent == [player_info.NAVER_TIMEOUT] * 2
    assert _get(player_info._session()) is None and len(sent) == 3   # 다른 종목은 따로 센다


def test_one_failure_does_not_stop_a_working_naver(monkeypatch):
    _answer(monkeypatch, requests.ReadTimeout("a"), 200, 503, 200)
    session = player_info._session()
    assert [_get(session) for _ in range(4)] == [None, 200, 503, 200]


def test_stalled_body_counts_as_a_failure(monkeypatch):
    class Stalled(requests.Response):
        @property
        def content(self):
            raise requests.ConnectionError("body stalled")

    def send(self, request, stream=False, **kwargs):
        response = Stalled()
        response.status_code = 200
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    session = player_info._session()
    assert _get(session) is None
    assert session.get_adapter(URL).failures == 1


def _game(home, hours=5, state="official", **extra):
    return {"league": "KBL", "game_datetime": (NOW + timedelta(hours=hours)).isoformat(),
            "home_team": home, "away_team": "나", "coverage": {"state": state}, **extra}


def test_previous_records_survive_only_a_failed_run():
    session = player_info._session()
    previous = [_game("가", mark="old"), _game("다", mark="old"), _game("라", hours=-30),
                _game("마", state="unavailable")]
    current = [_game("가", state="unavailable"), _game("바", mark="new")]
    assert player_info._keep_previous(session, current, previous, NOW) == current
    session.get_adapter(URL).missed = True
    kept = {g["home_team"]: g.get("mark") for g in player_info._keep_previous(session, current, previous, NOW)}
    assert kept == {"가": "old", "바": "new", "다": "old"}
    fresh = [_game("가", mark="new")]
    assert player_info._keep_previous(session, fresh, previous[:1], NOW) == fresh


def test_other_sites_keep_their_own_adapter():
    session = player_info._session()
    assert isinstance(session.get_adapter(URL), player_info._NaverAdapter)
    assert not isinstance(session.get_adapter("https://statsapi.mlb.com/"), player_info._NaverAdapter)
