import pytest
import requests
from requests.adapters import HTTPAdapter

import player_info

URL = "https://api-gw.sports.naver.com/schedule/games"


@pytest.fixture
def adapter(monkeypatch):
    adapter = player_info._NaverAdapter()
    monkeypatch.setattr(player_info, "_naver_adapter", adapter)
    return adapter


def test_silent_naver_is_asked_twice_across_sessions(adapter, monkeypatch):
    sent = []

    def silent(self, request, **kwargs):
        sent.append(kwargs["timeout"])
        raise requests.ReadTimeout("silent")

    monkeypatch.setattr(HTTPAdapter, "send", silent)
    for _ in range(4):
        with pytest.raises(requests.RequestException):
            player_info._session().get(URL, timeout=25)
    assert sent == [player_info.NAVER_TIMEOUT] * 2


def test_one_failure_does_not_stop_a_working_naver(adapter, monkeypatch):
    outcomes = [requests.ReadTimeout("once"), None, requests.ReadTimeout("once"), None]

    def flaky(self, request, **kwargs):
        outcome = outcomes.pop(0)
        if outcome:
            raise outcome
        response = requests.Response()
        response.status_code, response.request, response.url = 200, request, request.url
        response._content = b"{}"
        return response

    monkeypatch.setattr(HTTPAdapter, "send", flaky)
    for expected in (None, 200, None, 200):
        try:
            assert player_info._session().get(URL, timeout=25).status_code == expected
        except requests.ReadTimeout:
            assert expected is None
    assert not outcomes


def test_other_sites_keep_their_own_adapter(adapter):
    session = player_info._session()
    assert session.get_adapter(URL) is adapter
    assert session.get_adapter("https://statsapi.mlb.com/") is not adapter
