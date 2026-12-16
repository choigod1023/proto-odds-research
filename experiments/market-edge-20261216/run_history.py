"""Proto market edge study on historical products (2023 train / 2024 test).

Rules are frozen in docs/research/2026-12-16-market-edge-preregistration.md.
Usage: python experiments/market-edge-20261216/run_history.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent
SEED = 20261216
B = 2000
BINS = [1.0, 1.5, 2.0, 2.5, 3.5, 5.0, np.inf]
BIN_LABELS = ["1.00-1.49", "1.50-1.99", "2.00-2.49", "2.50-3.49", "3.50-4.99", "5.00+"]
TWO = {"홈승": 0, "핸디승": 0, "언더": 0, "홀": 0, "홈패": 1, "핸디패": 1, "오버": 1, "짝": 1}
THREE = {"홈승": 0, "핸디승": 0, "무승부": 1, "핸디무": 1, "①": 1, "⑤": 1, "홈패": 2, "핸디패": 2}
SPORT = {"sc": "축구", "bs": "야구", "bk": "농구", "vl": "배구"}


def strip_score(name: str, leading: bool) -> str:
    pattern = r"^[-+]?\d+(\.\d+)?\s+" if leading else r"\s+[-+]?\d+(\.\d+)?$"
    return re.sub(pattern, "", str(name)).strip()


def load() -> tuple[pd.DataFrame, dict]:
    games = pd.read_csv(ROOT / "data/processed/games.csv.tmp")
    audit = {"rows": int(len(games))}
    keep = games[(~games.is_void) & (games.result != "취소") & (games.n_way.isin([2, 3]))].copy()
    audit["after_void_cancel_nway"] = int(len(keep))
    vl_ou = (keep.sport == "vl") & (keep.market_family == "언더오버")
    audit["excluded_volleyball_over_under"] = int(vl_ou.sum())
    keep = keep[~vl_ou]
    rows, bad = [], 0
    for g in keep.itertuples(index=False):
        try:
            odds = [float(x) for x in str(g.odds).split(",")]
        except ValueError:
            bad += 1
            continue
        winner = (THREE if g.n_way == 3 else TWO).get(g.result)
        if len(odds) != g.n_way or winner is None or min(odds) <= 1.0:
            bad += 1
            continue
        over = sum(1 / o for o in odds)
        product = g.market_family
        if product == "핸디캡":
            product = f"핸디캡{g.n_way}"
        match = (g.year, g.round, g.date_text, strip_score(g.home, False), strip_score(g.away, True))
        for i, o in enumerate(odds):
            rows.append({
                "year": g.year, "round": g.round, "game_no": g.game_no,
                "match": "|".join(map(str, match)), "market_id": f"{g.year}-{g.round}-{g.game_no}",
                "sport": SPORT.get(g.sport, g.sport), "league": g.league, "product": product,
                "sel": i, "odds": o, "q": (1 / o) / over, "overround": over, "won": int(i == winner),
            })
    audit["excluded_bad_rows"] = bad
    d = pd.DataFrame(rows)
    d["bucket"] = pd.cut(d.odds, BINS, right=False, labels=BIN_LABELS).astype(str)
    d["profit"] = np.where(d.won == 1, d.odds - 1, -1.0)
    d["logit_q"] = np.log(d.q / (1 - d.q))
    audit["selection_rows"] = int(len(d))
    audit["markets"] = int(d.market_id.nunique())
    audit["matches"] = int(d.match.nunique())
    return d, audit


def boot_roi(sub: pd.DataFrame, rng: np.random.Generator) -> tuple[float, float, float]:
    if sub.empty:
        return (float("nan"),) * 3
    agg = sub.groupby("match").agg(p=("profit", "sum"), n=("profit", "size"))
    p, n = agg.p.to_numpy(), agg.n.to_numpy()
    idx = rng.integers(0, len(p), size=(B, len(p)))
    rois = p[idx].sum(1) / n[idx].sum(1)
    return float(p.sum() / n.sum()), float(np.percentile(rois, 2.5)), float(np.percentile(rois, 97.5))


def table(d: pd.DataFrame, keys: list[str], rng, min_n: int = 1) -> pd.DataFrame:
    out = []
    for k, sub in d.groupby(keys):
        if len(sub) < min_n:
            continue
        roi, lo, hi = boot_roi(sub, rng)
        k = k if isinstance(k, tuple) else (k,)
        out.append(dict(zip(keys, k), n=len(sub), hit=sub.won.mean(), implied=sub.q.mean(),
                        avg_odds=sub.odds.mean(), roi=roi, roi_lo=lo, roi_hi=hi))
    return pd.DataFrame(out)


def design(d: pd.DataFrame, level: str, cols=None) -> pd.DataFrame:
    x = pd.DataFrame({"logit_q": d.logit_q.to_numpy()}, index=d.index)
    if level in ("M2", "M3"):
        dummies = [pd.get_dummies(d.sport, prefix="s"), pd.get_dummies(d["product"], prefix="p"),
                   pd.get_dummies(d.bucket, prefix="b")]
        x = pd.concat([x] + dummies, axis=1)
    if level == "M3":
        sp = pd.get_dummies(d.sport + "x" + d["product"], prefix="sp")
        inter = pd.get_dummies(d.sport, prefix="lq").mul(d.logit_q, axis=0)
        x = pd.concat([x, sp, inter], axis=1)
    x = x.astype(float)
    if cols is not None:
        x = x.reindex(columns=cols, fill_value=0.0)
    return x


def logloss(y, p):
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def pick_bets(d: pd.DataFrame, p: np.ndarray, threshold: float) -> pd.DataFrame:
    t = d.assign(p_hat=p, ev=p * d.odds - 1)
    t = t[t.ev > threshold]
    return t.sort_values("ev", ascending=False).drop_duplicates("market_id")


def main() -> None:
    rng = np.random.default_rng(SEED)
    d, audit = load()
    train, test = d[d.year == 2023], d[d.year == 2024]
    audit.update(train_rows=int(len(train)), test_rows=int(len(test)))
    res: dict = {"audit": audit}

    # 1) Segment tables on all rows (descriptive), and per split.
    tables = {
        "sport": ["sport"], "sport_product": ["sport", "product"], "bucket": ["bucket"],
        "sport_product_bucket": ["sport", "product", "bucket"], "league": ["sport", "league"],
    }
    for name, keys in tables.items():
        t = table(d, keys, rng)
        t.to_csv(OUT / f"history_{name}.csv", index=False, encoding="utf-8-sig")
    # Favourite / underdog split per sport x product (selection with lowest odds in market = favourite).
    fav = d.groupby("market_id").odds.transform("min") == d.odds
    t = table(d.assign(role=np.where(fav, "정배", "역배")), ["sport", "product", "role"], rng)
    t.to_csv(OUT / "history_role.csv", index=False, encoding="utf-8-sig")

    # 2) Regression models.
    models = {}
    for level in ("M1", "M2", "M3"):
        xtr = design(train, level)
        clf = LogisticRegression(C=1.0, max_iter=5000).fit(xtr, train.won)
        xte = design(test, level, cols=xtr.columns)
        p = clf.predict_proba(xte)[:, 1]
        coefs = dict(zip(["intercept"] + list(xtr.columns), [float(clf.intercept_[0])] + clf.coef_[0].tolist()))
        entry = {"test_logloss": logloss(test.won.to_numpy(), p),
                 "test_brier": float(np.mean((p - test.won) ** 2)), "coefficients": coefs}
        for th in (0.0, 0.05):
            bets = pick_bets(test, p, th)
            roi, lo, hi = boot_roi(bets, rng)
            entry[f"bets_ev_gt_{th}"] = {"n": int(len(bets)), "hit": float(bets.won.mean()) if len(bets) else None,
                                         "avg_odds": float(bets.odds.mean()) if len(bets) else None,
                                         "roi": roi, "roi_lo": lo, "roi_hi": hi,
                                         "by_sport_product": bets.groupby(["sport", "product"]).profit.agg(["size", "mean"]).reset_index().to_dict("records")}
        entry["adopted"] = bool(entry["bets_ev_gt_0.0"]["n"] >= 300 and entry["bets_ev_gt_0.0"]["roi"] > 0
                                and entry["bets_ev_gt_0.0"]["roi_lo"] > 0)
        models[level] = entry
    m0 = test.q.to_numpy()
    models["M0"] = {"test_logloss": logloss(test.won.to_numpy(), m0), "test_brier": float(np.mean((m0 - test.won) ** 2))}
    for level in ("M1", "M2", "M3"):
        models[level]["adopted"] = models[level]["adopted"] and models[level]["test_logloss"] < models["M0"]["test_logloss"]
    res["models"] = models

    # 3) Preselected cells: chosen on train, evaluated on test.
    cells = table(train, ["sport", "product", "bucket"], rng, min_n=200)
    chosen = cells[cells.roi_lo > 0]
    res["train_cells_checked"] = int(len(cells))
    res["train_cells_selected"] = chosen.to_dict("records")
    if len(chosen):
        key = chosen[["sport", "product", "bucket"]].apply(tuple, axis=1).tolist()
        mask = test[["sport", "product", "bucket"]].apply(tuple, axis=1).isin(key)
        roi, lo, hi = boot_roi(test[mask], rng)
        res["selected_cells_test"] = {"n": int(mask.sum()), "roi": roi, "roi_lo": lo, "roi_hi": hi,
                                      "adopted": bool(mask.sum() >= 300 and roi > 0 and lo > 0)}
    else:
        res["selected_cells_test"] = {"n": 0, "adopted": False, "note": "no train cell passed n>=200 and roi_lo>0"}
    # Best train cells by point ROI for context (not a selection rule).
    res["train_top_cells_by_roi"] = cells.sort_values("roi", ascending=False).head(10).to_dict("records")
    test_cells = table(test, ["sport", "product", "bucket"], rng, min_n=200)
    res["test_cells_roi_lo_positive"] = test_cells[test_cells.roi_lo > 0].to_dict("records")
    res["test_cells_checked"] = int(len(test_cells))

    (OUT / "history_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "models"}, ensure_ascii=False, indent=1, default=float)[:6000])
    for k, v in models.items():
        print(k, {kk: vv for kk, vv in v.items() if kk not in ("coefficients",)})


if __name__ == "__main__":
    main()
