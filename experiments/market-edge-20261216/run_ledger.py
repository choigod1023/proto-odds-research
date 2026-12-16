"""Segment hit-rate / ROI tables for the operating ledger export.

Usage: python experiments/market-edge-20261216/run_ledger.py
Input: ledger_export_20261216.json.gz produced by export_ledger.py (read-only server export).
"""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parent
SEED = 20261216
B = 2000
BINS = [1.0, 1.5, 2.0, 2.5, 3.5, 5.0, np.inf]
LABELS = ["1.00-1.49", "1.50-1.99", "2.00-2.49", "2.50-3.49", "3.50-4.99", "5.00+"]
SPORT = {"sc": "축구", "bs": "야구", "bk": "농구", "vl": "배구"}


def t(v):
    return datetime.fromisoformat(str(v).replace("Z", "+00:00"))


def timely(p):
    try:
        cut = t(p["kickoff"]) - timedelta(minutes=30)
        return all(t(p[k]) < cut for k in ("as_of", "captured_at"))
    except (KeyError, TypeError, ValueError):
        return False


def row(kind, p, market, model, odds, grade):
    fx = p.get("fixture") or {}
    res = (grade or {}).get("result")
    if res not in ("hit", "miss", "void"):
        return None
    net = float(grade["net_units"]) if grade.get("net_units") is not None else (
        float(odds) - 1 if res == "hit" else (-1.0 if res == "miss" else 0.0))
    return {"kind": kind, "event": p["event_id"], "kickoff": p["kickoff"][:10],
            "sport": SPORT.get(fx.get("sport"), fx.get("sport")), "league": fx.get("league"),
            "market": market, "model": model, "odds": float(odds), "result": res, "profit": net}


def build():
    d = json.load(gzip.open(OUT / "ledger_export_20261216.json.gz", "rt", encoding="utf-8"))
    s = d["settlements"]
    rows, audit = [], {"rows_read": d["rows_read"], "latest_predictions": len(d["predictions"])}
    late = 0
    for p in d["predictions"]:
        st = s.get(p["snapshot_id"]) or {}
        if not timely(p):
            late += 1
            continue
        if p.get("action") == "market_reference" and p.get("odds"):
            r = st.get("result")
            g = {"result": r} if isinstance(r, str) else None
            rows.append(row("winner_operating", p, p.get("market"), p.get("operating_model"), p["odds"], g))
        fp = p.get("featured_pick") or {}
        if fp.get("version") == "featured-pregame-v1":
            rows.append(row("featured", p, fp.get("market"), "featured-pregame-v1", fp["odds"], st.get("featured_pick_result")))
        results = st.get("market_recommendation_results") or {}
        for it in p.get("market_items") or []:
            g = results.get(it["offer_id"])
            rows.append(row("market_item", p, it["market"], it["model"], it["odds"], g))
            for name, a in (it.get("comparisons") or {}).items():
                cg = ((g or {}).get("comparisons") or {}).get(name)
                if a.get("odds") and cg:
                    rows.append(row("comparison", p, it["market"], name, a["odds"], cg))
    audit["excluded_not_before_t30"] = late
    df = pd.DataFrame([r for r in rows if r])
    df["bucket"] = pd.cut(df.odds, BINS, right=False, labels=LABELS).astype(str)
    df["won"] = (df.result == "hit").astype(int)
    return df, audit


def boot(sub, rng):
    agg = sub.groupby("event").agg(p=("profit", "sum"), n=("profit", "size"))
    p, n = agg.p.to_numpy(), agg.n.to_numpy()
    idx = rng.integers(0, len(p), size=(B, len(p)))
    r = p[idx].sum(1) / n[idx].sum(1)
    return float(p.sum() / n.sum()), float(np.percentile(r, 2.5)), float(np.percentile(r, 97.5))


def table(df, keys, rng):
    out = []
    for k, sub in df.groupby(keys):
        k = k if isinstance(k, tuple) else (k,)
        dec = sub[sub.result != "void"]
        roi, lo, hi = boot(sub, rng)
        out.append(dict(zip(keys, k), n=len(sub), voids=int((sub.result == "void").sum()),
                        hit=float(dec.won.mean()) if len(dec) else None,
                        breakeven_hit=float((1 / dec.odds).mean()) if len(dec) else None,
                        avg_odds=float(sub.odds.mean()), roi=roi, roi_lo=lo, roi_hi=hi))
    return pd.DataFrame(out)


def main():
    rng = np.random.default_rng(SEED)
    df, audit = build()
    audit["rows_by_kind"] = df.kind.value_counts().to_dict()
    audit["date_range"] = [df.kickoff.min(), df.kickoff.max()]
    res = {"audit": audit}
    specs = {"kind_model": ["kind", "model"], "kind_sport": ["kind", "sport"],
             "kind_market": ["kind", "market"], "kind_bucket": ["kind", "bucket"],
             "kind_sport_market": ["kind", "sport", "market"], "kind_league": ["kind", "sport", "league"],
             "market_item_model_market_bucket": ["kind", "model", "market", "bucket"]}
    for name, keys in specs.items():
        tb = table(df, keys, rng)
        tb.to_csv(OUT / f"ledger_{name}.csv", index=False, encoding="utf-8-sig")
        res[name] = tb.to_dict("records")
    (OUT / "ledger_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print(json.dumps(audit, ensure_ascii=False))
    pd.set_option("display.width", 220)
    for name in ("kind_model", "kind_sport", "kind_market", "kind_bucket"):
        print(pd.read_csv(OUT / f"ledger_{name}.csv").round(3).to_string(index=False))


if __name__ == "__main__":
    main()
