from contextlib import nullcontext
from types import SimpleNamespace
import threading
import pytest
from deploy import supervisor as s


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(s, '_memory_heavy_lock', threading.Lock())
    monkeypatch.setattr(s, '_light_collector_lock', threading.Lock())
    monkeypatch.setattr(s, '_odds_recommendation_lock', threading.Lock())
    monkeypatch.setattr(s, '_market_cycle_pending', threading.Event())
    monkeypatch.setattr(s, '_tipster_publish_pending', threading.Event())
    monkeypatch.setattr(s, '_tipster_wait_started', None)
    monkeypatch.setattr(s, '_odds_yielded_tipster_waits', {})
    monkeypatch.setattr(s, '_tailslips_wait_started', None)
    monkeypatch.setattr(s, '_m0_wait_started', None, raising=False)
    monkeypatch.setattr(s, '_available_memory_mb', lambda: 700)


@pytest.mark.parametrize('name', ['공개 픽스터', '다종목 픽스터'])
def test_changed_evidence_publishes_under_heavy_lock_after_collection(monkeypatch, name):
    light = name in s.LIGHT_COLLECTORS
    revisions = iter([None, ('new', '2026-10-28T07:00:00Z', 'first_observed')])
    monkeypatch.setattr(s, '_tipster_revision', lambda n: next(revisions))
    order = []
    def collect(cmd, **kw):
        assert s._memory_heavy_lock.locked() == (not light)
        assert s._light_collector_lock.locked() == light
        assert kw['timeout'] == 600
        order.append('collector_exit')
        return SimpleNamespace(returncode=0)
    def publish():
        assert order == ['collector_exit']
        assert s._memory_heavy_lock.locked()
        assert not s._light_collector_lock.locked()
        assert s._tipster_publish_pending.is_set()
        order.append('publish')
        s._tipster_publish_pending.clear()
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(s.subprocess, 'run', collect)
    monkeypatch.setattr(s, '_run_market_refresh', publish)
    with nullcontext() if light else s._memory_heavy_lock:
        assert s._collect_tipster_and_publish(name, ['collector']) == 0
    assert order == ['collector_exit', 'publish']
    assert not s._memory_heavy_lock.locked()


def test_light_intake_runs_during_heavy_publish_and_defers_changed_evidence(monkeypatch):
    revisions = iter([None, ('new',)])
    monkeypatch.setattr(s, '_tipster_revision', lambda name: next(revisions))
    monkeypatch.setattr(s, '_available_memory_mb', lambda: 192)
    monkeypatch.setattr(s, 'LIGHT_COLLECTOR_MIN_AVAILABLE_MB', 192)
    calls = []
    def collect(cmd, **kw):
        assert s._light_collector_lock.locked() and s._memory_heavy_lock.locked()
        assert s._tipster_wait_started is None
        calls.append((cmd, kw['timeout']))
        return SimpleNamespace(returncode=0)
    def stop(seconds):
        assert seconds == 900
        raise StopIteration
    monkeypatch.setattr(s.subprocess, 'run', collect)
    monkeypatch.setattr(s.time, 'sleep', stop)
    monkeypatch.setattr(s, '_run_market_refresh', lambda: pytest.fail('heavy slot busy'))
    with s._memory_heavy_lock, pytest.raises(StopIteration):
        s.run_looper('다종목 픽스터', ['article'], 900)
    assert calls == [(['article'], 600)]
    assert not s._light_collector_lock.locked()
    assert s._tipster_publish_pending.is_set()


def test_light_intake_rechecks_market_and_memory_without_holding_locks(monkeypatch):
    monkeypatch.setattr(s, 'LIGHT_COLLECTOR_MIN_AVAILABLE_MB', 224)
    readings = iter([700, None, 223, 224])
    monkeypatch.setattr(s, '_available_memory_mb', lambda: next(readings))
    s._market_cycle_pending.set()
    waits = []
    def wait(seconds):
        assert not s._light_collector_lock.locked() and not s._memory_heavy_lock.locked()
        waits.append(seconds)
        s._market_cycle_pending.clear()
    monkeypatch.setattr(s.time, 'sleep', wait)
    with s._light_collector_slot('다종목 픽스터'):
        assert waits == [5, 5, 5]
        assert s._light_collector_lock.locked() and not s._memory_heavy_lock.locked()


def test_market_and_light_collector_are_mutually_exclusive_in_both_orders(monkeypatch):
    calls = []
    def market(cmd, **kw):
        assert cmd[-1] == 'src/live_market_refresh.py'
        assert s._light_collector_lock.locked()
        calls.append(cmd[-1])
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(s.subprocess, 'run', market)
    monkeypatch.setattr(s, 'release_unused_heap', lambda: None)
    monkeypatch.setattr(s, '_mark_market_refresh_ok', lambda: None)
    # Do not depend on the host's free memory or another test's pending cycle.
    monkeypatch.setattr(s, '_available_memory_mb', lambda: 900)
    monkeypatch.setattr(s, '_publish_match_responses', lambda: None)
    s._market_cycle_pending.clear()
    with s._light_collector_slot('다종목 픽스터'):
        assert s._run_market_refresh().returncode == 1
        assert calls == []
    assert s._run_market_refresh().returncode == 0
    assert len(calls) == 1 and not s._light_collector_lock.locked()


def test_publication_does_not_acknowledge_an_article_received_after_decision(monkeypatch):
    monkeypatch.setattr(s.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(s, 'release_unused_heap', lambda: None)
    monkeypatch.setattr(s, '_mark_market_refresh_ok', lambda: None)
    revisions = iter([None, ('new',)])
    monkeypatch.setattr(s, '_tipster_revision', lambda name: next(revisions))
    def publish():
        assert s._memory_heavy_lock.locked() and not s._light_collector_lock.locked()
        assert s._collect_tipster_and_publish('다종목 픽스터', ['article']) == 0
    monkeypatch.setattr(s, '_publish_match_responses', publish)
    s._tipster_publish_pending.set()
    with s._memory_heavy_lock:
        assert s._run_market_refresh().returncode == 0
    assert s._tipster_publish_pending.is_set()


def test_unchanged_evidence_does_not_add_expensive_refresh(monkeypatch):
    monkeypatch.setattr(s, '_tipster_revision', lambda n: ('same', 'time', 'first_observed'))
    monkeypatch.setattr(s.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(s, '_run_market_refresh', lambda: pytest.fail('no changed input'))
    assert s._collect_tipster_and_publish('공개 픽스터', ['collector']) == 0


def test_failed_handoff_retains_signal_and_bypasses_old_cooldown(monkeypatch):
    revisions = iter([None, ('new', 'time', 'first_observed')])
    monkeypatch.setattr(s, '_tipster_revision', lambda n: next(revisions))
    monkeypatch.setattr(s.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(s, '_run_market_refresh', lambda: SimpleNamespace(returncode=1))
    assert s._collect_tipster_and_publish('공개 픽스터', ['collector']) == 0
    assert s._tipster_publish_pending.is_set()
    monkeypatch.setattr(s, '_next_recommendation_refresh', float('inf'))
    calls = []
    monkeypatch.setattr(s, '_refresh_recommendation_in_slot', lambda **kw: calls.append(kw) or True)
    assert s._refresh_recommendation_after_odds()
    assert calls == [{'repair': True}]


def test_oldest_collector_wins_and_new_odds_yields_but_retry_does_not(monkeypatch):
    monkeypatch.setattr(s.time, 'monotonic', lambda: 200.)
    monkeypatch.setattr(s, '_tailslips_wait_started', 0.)
    monkeypatch.setattr(s, '_tipster_wait_started', 30.)
    assert s._preferred_tipster() == '공개 픽스터'
    # A retry window may have expired immediately before yielding a new poll.
    s._market_cycle_pending.set()
    monkeypatch.setattr(s.subprocess, 'run', lambda *a, **kw: pytest.fail('new collection must yield'))
    assert s._run_odds_cycle(['odds']) == (0, False)
    assert not s._market_cycle_pending.is_set()
    monkeypatch.setattr(s, '_refresh_market_after_collection', lambda: 0)
    assert s._run_odds_cycle(['odds'], market_retry=True) == (0, False)



def test_odds_looper_yield_defers_pending_recommendations_but_not_market_retry(monkeypatch):
    now = [200.]
    monkeypatch.setattr(s.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(s, '_tailslips_wait_started', 0.)
    s._tipster_publish_pending.set()
    calls = []
    monkeypatch.setattr(s, '_refresh_recommendation_in_slot', lambda **kw: calls.append(kw) or True)
    def stop_after_one_cycle(_):
        raise StopIteration
    monkeypatch.setattr(s.time, 'sleep', stop_after_one_cycle)
    with pytest.raises(StopIteration):
        s.run_looper('실시간 배당', ['odds'], 60)
    assert calls == []
    assert not s._refresh_recommendation_after_odds(repair=True)
    assert s._tipster_publish_pending.is_set()
    monkeypatch.setattr(s, '_refresh_market_after_collection', lambda: calls.append('market') or 0)
    assert s._run_odds_cycle(['odds'], market_retry=True) == (0, False)
    assert calls == ['market']
    now[0] += 60
    assert s._refresh_recommendation_after_odds(repair=True)
    assert calls == ['market', {'repair': True}]


def test_yield_rechecked_inside_recommendation_lock_and_market_retry_still_runs(monkeypatch):
    monkeypatch.setattr(s.time, 'monotonic', lambda: 200.)
    monkeypatch.setattr(s, '_tipster_wait_started', 0.)
    s._tipster_publish_pending.set()
    assert s._run_odds_cycle(['odds']) == (0, False)
    monkeypatch.setattr(s.subprocess, 'run', lambda *a, **kw: pytest.fail('recommendation ran'))
    assert not s._refresh_recommendation_in_slot(repair=True)
    assert not s._memory_heavy_lock.locked()
    calls = []
    monkeypatch.setattr(s, '_run_market_refresh', lambda: calls.append('market') or SimpleNamespace(returncode=0))
    assert s._run_odds_cycle(['odds'], market_retry=True) == (0, False)
    assert calls == ['market']
    monkeypatch.setattr(s, '_tipster_wait_started', None)
    assert not s._tipster_yield_active()

def test_tailslips_gets_the_reserved_slot_and_clears_it_on_failure(monkeypatch):
    monkeypatch.setattr(s.time, 'monotonic', lambda: 200.)
    monkeypatch.setattr(s, '_tailslips_wait_started', 0.)
    with s._background_slot('공개 픽스터'):
        assert s._memory_heavy_lock.locked()
    monkeypatch.setattr(s, '_collect_tipster_and_publish', lambda *a: (_ for _ in ()).throw(TimeoutError()))
    def stop(seconds):
        assert seconds == 900
        assert s._tailslips_wait_started is None
        raise StopIteration
    monkeypatch.setattr(s.time, 'sleep', stop)
    with pytest.raises(StopIteration):
        s.run_looper('공개 픽스터', ['collector'], 900)


def test_only_successful_publication_acknowledges_changed_inputs(monkeypatch):
    monkeypatch.setattr(s, '_score_refresh_lock', threading.Lock())
    monkeypatch.setattr(s, 'release_unused_heap', lambda: True)
    monkeypatch.setattr(s, '_release_match_working_set', lambda: None)
    monkeypatch.setattr(s.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0))
    s._tipster_publish_pending.set()
    def fail(): raise RuntimeError('publication failed')
    monkeypatch.setattr(s, '_publish_match_responses', fail)
    assert s._run_market_refresh().returncode == 1
    assert s._tipster_publish_pending.is_set()
    monkeypatch.setattr(s, '_publish_match_responses', lambda: None)
    assert s._run_market_refresh().returncode == 0
    assert not s._tipster_publish_pending.is_set()


def test_low_memory_wait_yields_once_then_odds_continue_and_next_wait_gets_a_turn(monkeypatch):
    monkeypatch.setattr(s.time, 'monotonic', lambda: 500.)
    monkeypatch.setattr(s, '_available_memory_mb', lambda: 300)
    monkeypatch.setattr(s, '_tipster_wait_started', 100.)
    calls = []
    monkeypatch.setattr(s.subprocess, 'run', lambda *a, **kw: calls.append('odds') or SimpleNamespace(returncode=0))
    monkeypatch.setattr(s, '_refresh_market_after_collection', lambda: 0)
    assert s._run_odds_cycle(['odds']) == (0, False)
    assert calls == []
    assert s._run_odds_cycle(['odds']) == (0, False)
    assert s._run_odds_cycle(['odds']) == (0, False)
    assert calls == ['odds', 'odds']
    # A new waiting episode is entitled to one opportunity again.
    s._tipster_wait_started = 200.
    assert s._run_odds_cycle(['odds']) == (0, False)
    assert calls == ['odds', 'odds']
    assert s._run_odds_cycle(['odds']) == (0, False)
    assert calls == ['odds', 'odds', 'odds']


def test_persistent_wait_gets_bounded_repeat_opportunity_without_interrupting_retry(monkeypatch):
    now=[500.]
    monkeypatch.setattr(s.time,'monotonic',lambda:now[0])
    monkeypatch.setattr(s,'_tipster_wait_started',100.)
    calls=[]
    monkeypatch.setattr(s.subprocess,'run',lambda *a,**k: calls.append('odds') or SimpleNamespace(returncode=0))
    monkeypatch.setattr(s,'_refresh_market_after_collection',lambda:0)
    assert s._run_odds_cycle(['odds'])==(0,False) and not calls
    now[0]+=899
    assert s._run_odds_cycle(['odds'])==(0,False) and calls==['odds']
    now[0]+=1
    assert s._run_odds_cycle(['odds'],market_retry=True)==(0,False) and calls==['odds']
    assert s._run_odds_cycle(['odds'])==(0,False) and calls==['odds']
    assert s._run_odds_cycle(['odds'])==(0,False) and calls==['odds','odds']

def test_low_headroom_reclaims_only_when_preferred_and_still_requires_gate(monkeypatch):
    now=[200.]; readings=iter([300,400,511,512]); events=[]
    monkeypatch.setattr(s.time,'monotonic',lambda:now[0])
    monkeypatch.setattr(s,'_tailslips_wait_started',0.)
    monkeypatch.setattr(s,'_available_memory_mb',lambda:next(readings))
    monkeypatch.setattr(s,'_release_match_working_set',lambda:events.append('drop'))
    monkeypatch.setattr(s,'release_unused_heap',lambda:events.append('trim'))
    def sleep(seconds):
        assert not s._memory_heavy_lock.locked()
        now[0]+=seconds
    monkeypatch.setattr(s.time,'sleep',sleep)
    with s._background_slot('공개 픽스터'):
        assert events==['drop','trim'] and s._memory_heavy_lock.locked()
    assert now[0]==260.

def test_reclaim_failure_does_not_bypass_headroom_or_hold_lock(monkeypatch):
    now=[200.]; readings=iter([300,600]); sleeps=[]
    monkeypatch.setattr(s.time,'monotonic',lambda:now[0])
    monkeypatch.setattr(s,'_tailslips_wait_started',0.)
    monkeypatch.setattr(s,'_available_memory_mb',lambda:next(readings))
    def failure(): raise RuntimeError('temporary failure')
    monkeypatch.setattr(s,'_release_match_working_set',failure)
    def wait(seconds):
        assert not s._memory_heavy_lock.locked()
        sleeps.append(seconds);now[0]+=seconds
    monkeypatch.setattr(s.time,'sleep',wait)
    with s._background_slot('공개 픽스터'):
        assert sleeps==[30] and s._memory_heavy_lock.locked()


def test_pending_market_retry_prevents_tipster_reclaim(monkeypatch):
    now=[200.];monkeypatch.setattr(s.time,'monotonic',lambda:now[0])
    monkeypatch.setattr(s,'_tailslips_wait_started',0.)
    monkeypatch.setattr(s,'_available_memory_mb',lambda:600 if not s._market_cycle_pending.is_set() else 300)
    monkeypatch.setattr(s,'_release_match_working_set',lambda:pytest.fail('market reservation must win'))
    s._market_cycle_pending.set()
    def wait(seconds):
        assert not s._memory_heavy_lock.locked();s._market_cycle_pending.clear();now[0]+=seconds
    monkeypatch.setattr(s.time,'sleep',wait)
    with s._background_slot('공개 픽스터'): assert s._memory_heavy_lock.locked()


@pytest.mark.parametrize('name,field,timeout', [('공개 픽스터','_tailslips_wait_started',600),('다종목 픽스터','_tipster_wait_started',600),('KBO M0 사전예측','_m0_wait_started',180)])
def test_each_source_tracks_wait_and_releases_priority_after_failure(monkeypatch,name,field,timeout):
    monkeypatch.setattr(s.time,'monotonic',lambda:200.)
    def collect(cmd,**kw):
        assert getattr(s,field) == (None if name in s.LIGHT_COLLECTORS else 200.)
        assert s._memory_heavy_lock.locked() == (name in s.MEMORY_HEAVY_LOOPERS)
        assert s._light_collector_lock.locked() == (name in s.LIGHT_COLLECTORS)
        assert kw['timeout']==timeout
        raise ValueError('synthetic source failure')
    monkeypatch.setattr(s.subprocess,'run',collect)
    def stop_after_cycle(_):
        raise StopIteration
    monkeypatch.setattr(s.time,'sleep',stop_after_cycle)
    with pytest.raises(StopIteration):s.run_looper(name,['collector'],300)
    assert getattr(s,field) is None
    assert not s._memory_heavy_lock.locked()
    assert not s._light_collector_lock.locked()


def test_oldest_m0_gets_same_bounded_source_opportunity(monkeypatch):
    now=[200.]
    monkeypatch.setattr(s.time,'monotonic',lambda:now[0])
    monkeypatch.setattr(s,'_m0_wait_started',0.)
    monkeypatch.setattr(s,'_tipster_wait_started',30.)
    assert s._preferred_tipster()=='KBO M0 사전예측'
    calls=[]
    monkeypatch.setattr(s.subprocess,'run',lambda *a,**kw:calls.append('odds') or SimpleNamespace(returncode=0))
    monkeypatch.setattr(s,'_refresh_market_after_collection',lambda:0)
    s._market_cycle_pending.set()
    assert s._run_odds_cycle(['odds'])==(0,False) and not calls
    assert not s._market_cycle_pending.is_set() and s._tipster_yield_active()
    assert s._run_odds_cycle(['odds'],market_retry=True)==(0,False)
    now[0]+=60
    assert not s._tipster_yield_active()
    assert s._run_odds_cycle(['odds'])==(0,False) and calls==['odds']
    monkeypatch.setattr(s,'_m0_wait_started',None)
    assert s._preferred_tipster()=='다종목 픽스터'


def test_reserved_m0_still_requires_headroom_and_does_not_overlap(monkeypatch):
    monkeypatch.setattr(s.time,'monotonic',lambda:200.)
    monkeypatch.setattr(s,'_m0_wait_started',0.)
    monkeypatch.setattr(s,'_release_match_working_set',lambda:None)
    monkeypatch.setattr(s,'release_unused_heap',lambda:None)
    monkeypatch.setattr(s,'_available_memory_mb',lambda:511)
    monkeypatch.setattr(s.time,'sleep',lambda _:(_ for _ in ()).throw(RuntimeError('bounded synthetic wait')))
    with pytest.raises(RuntimeError,match="bounded synthetic wait"):
        with s._background_slot('KBO M0 사전예측'):pytest.fail('below unchanged 512MiB gate')
    assert not s._memory_heavy_lock.locked()
    monkeypatch.setattr(s,'_available_memory_mb',lambda:512)
    with s._background_slot('KBO M0 사전예측'):
        assert s._memory_heavy_lock.locked()
    assert not s._memory_heavy_lock.locked()
