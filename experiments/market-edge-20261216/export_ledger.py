"""Read-only compact export of operating recommendations and settlements.

Runs on the server: python3 export_ledger.py /data/proodd.sqlite3 /tmp/ledger_export.json.gz
Streams one row at a time to stay within the 1 GB machine.
"""
import gzip, json, sqlite3, sys
from datetime import datetime, timezone

MIN = datetime.min.replace(tzinfo=timezone.utc)


def instant(v):
    try:
        t = datetime.fromisoformat(str(v).replace('Z', '+00:00'))
        return t.astimezone(timezone.utc) if t.utcoffset() is not None else MIN
    except (TypeError, ValueError):
        return MIN


def arm(a):
    return {k: a.get(k) for k in ('selection', 'odds', 'offer_id', 'probability', 'estimated_roi', 'model') if k in a}


def compact_prediction(r, captured_at):
    p = r.get('predictions') or {}
    fx = (r.get('features') or {}).get('fixture') or {}
    mk = p.get('market_recommendations') or {}
    items = []
    if mk.get('version') == 'multi-market-recommendations-v1':
        for i in mk.get('items') or []:
            terms = i.get('terms') or {}
            items.append({'offer_id': i.get('offer_id'), 'market': i.get('market'), 'label': i.get('label'),
                          'line': i.get('line'), 'selection': i.get('selection'), 'odds': i.get('odds'),
                          'model': i.get('model'), 'probability': i.get('probability'),
                          'estimated_roi': i.get('estimated_roi'), 'selection_source': i.get('selection_source'),
                          'sport': terms.get('sport'), 'league': terms.get('league'),
                          'comparisons': {n: arm(a) for n, a in (i.get('comparisons') or {}).items() if isinstance(a, dict)}})
    fp = p.get('featured_pick') or {}
    return {'event_id': r.get('event_id'), 'snapshot_id': r.get('snapshot_id'), 'as_of': r.get('as_of'),
            'kickoff': r.get('kickoff'), 'captured_at': captured_at, 'seq': r.get('ledger_sequence'),
            'fixture': {k: fx.get(k) for k in ('sport', 'league', 'home', 'away', 'round', 'game_no') if k in fx},
            'action': p.get('action'), 'market': p.get('market'), 'selection': p.get('selection'),
            'odds': p.get('odds'), 'operating_model': (r.get('versions') or {}).get('operating_model'),
            'featured_pick': {k: fp.get(k) for k in ('version', 'market', 'label', 'line', 'selection', 'odds',
                                                     'probability', 'offer_id')} if fp else None,
            'market_items': items}


def main(db, out):
    c = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
    latest, settle, n = {}, {}, 0
    for seq, rtype, captured_at, raw in c.execute(
            'select ledger_sequence, record_type, captured_at, record_json from prediction_records order by ledger_sequence'):
        n += 1
        if rtype == 'prediction':
            r = json.loads(raw)
            r.setdefault('ledger_sequence', seq)
            cur = latest.get(r.get('event_id'))
            order = (instant(r.get('as_of')), seq)
            if cur is None or order >= cur[0]:
                latest[r.get('event_id')] = (order, compact_prediction(r, captured_at))
        elif rtype == 'settlement':
            r = json.loads(raw)
            o = r.get('outcome') or {}
            settle[r.get('snapshot_id')] = {'settled_at': r.get('settled_at'), 'result': o.get('result'),
                'featured_pick_result': o.get('featured_pick_result'),
                'market_recommendation_results': o.get('market_recommendation_results') or {},
                'score': o.get('score')}
    preds = [v for _, v in latest.values()]
    with gzip.open(out, 'wt', encoding='utf-8') as f:
        json.dump({'rows_read': n, 'predictions': preds,
                   'settlements': {p['snapshot_id']: settle.get(p['snapshot_id']) for p in preds if p['snapshot_id'] in settle}},
                  f, ensure_ascii=False)
    print('done', n, len(preds), len(settle))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
