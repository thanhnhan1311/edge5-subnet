#!/usr/bin/env python3
"""Replay Edge5's scoring rule on recorded 5-minute BTC Up/Down rounds.

Inputs (CSV):
  ticks.csv   ts_ms, round_start_ms, time_left_s, up_price, down_price, spot
  rounds.csv  round_start_ms, winner (Up | Down)

For every round and checkpoint (0, 60, 120, 180, 240 s after open) it computes the
volatility formula and the market-implied probability, then scores simple miners by
Brier skill against both. Edge5 pays only skill against both, so the last column is the
smaller of the two. This produced the "Evidence" table in the README.

  python scripts/replay.py data/ticks.csv.gz data/rounds.csv --out replay.json
"""
import argparse
import json
import math

import numpy as np
import pandas as pd
from scipy.stats import norm

CHECKPOINTS = [0, 60, 120, 180, 240]
TOL_S = 6.0
VOL_LOOKBACK_S = 3600
MIN_VOL_TICKS = 100
P_MIN, P_MAX = 0.01, 0.99


def clip(p):
    return np.clip(np.asarray(p, dtype=float), P_MIN, P_MAX)


def build_rows(t, r):
    ts, spot = t.ts_ms.to_numpy(), t.spot.to_numpy()
    by_round = {k: g for k, g in t.groupby("round_start_ms")}
    rows = []
    for rd in r.itertuples():
        g = by_round.get(rd.round_start_ms)
        if g is None or len(g) < 5:
            continue
        g_open = g.iloc[(g.time_left_s - 300).abs().argsort()[:1]]
        if abs(float(g_open.time_left_s.iloc[0]) - 300) > 10:
            continue
        spot_open = float(g_open.spot.iloc[0])
        y = 1 if rd.winner == "Up" else 0
        for c in CHECKPOINTS:
            i = (g.time_left_s - (300 - c)).abs().idxmin()
            tick = t.loc[i]
            if abs(tick.time_left_s - (300 - c)) > TOL_S:
                continue
            lo = np.searchsorted(ts, tick.ts_ms - VOL_LOOKBACK_S * 1000)
            hi = np.searchsorted(ts, tick.ts_ms, side="right")
            if hi - lo < MIN_VOL_TICKS:
                continue
            lr, dt = np.diff(np.log(spot[lo:hi])), np.diff(ts[lo:hi]) / 1000.0
            ok = dt > 0
            var = float(np.sum(lr[ok] ** 2) / np.sum(dt[ok])) if ok.any() else 0.0
            if var <= 0:
                continue
            x = math.log(float(tick.spot) / spot_open)
            formula = float(norm.cdf(x / (math.sqrt(var) * math.sqrt(max(float(tick.time_left_s), 1.0)))))
            market = float(tick.up_price) / float(tick.up_price + tick.down_price)
            j = np.searchsorted(ts, tick.ts_ms - 60_000)
            r60 = math.log(float(tick.spot) / spot[j]) if j < hi else 0.0
            rows.append(dict(round=rd.round_start_ms, checkpoint=c, y=y, formula=formula,
                             market=market, r60=r60))
    return pd.DataFrame(rows)


def skill(p, base, y):
    return 100.0 * (1.0 - np.mean((clip(p) - y) ** 2) / np.mean((clip(base) - y) ** 2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ticks")
    ap.add_argument("rounds")
    ap.add_argument("--out")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()

    t = pd.read_csv(a.ticks).dropna(subset=["spot", "up_price", "down_price", "time_left_s"])
    t = t[(t.spot > 0) & (t.up_price + t.down_price > 0)].sort_values("ts_ms").reset_index(drop=True)
    r = pd.read_csv(a.rounds)
    r = r[r.winner.isin(["Up", "Down"])].drop_duplicates("round_start_ms")
    df = build_rows(t, r)
    rng = np.random.default_rng(a.seed)
    y, m, f = df.y.to_numpy(), clip(df.market), clip(df.formula)

    miners = {
        "Market copier": m,
        "Blend: half formula, half market": clip(0.5 * f + 0.5 * m),
        "Formula only": f,
        "Momentum (formula +/- 0.05 by 60 s return)": clip(f + 0.05 * np.sign(df.r60.to_numpy())),
        "Always 0.5": np.full(len(df), 0.5),
        "Random guesser": rng.uniform(P_MIN, P_MAX, len(df)),
    }
    table = {name: {"brier": round(float(np.mean((clip(p) - y) ** 2)), 4),
                    "skill_vs_formula_pct": round(float(skill(p, f, y)), 2),
                    "skill_vs_market_pct": round(float(skill(p, m, y)), 2)}
             for name, p in miners.items()}
    for v in table.values():
        v["edge5_pct"] = min(v["skill_vs_formula_pct"], v["skill_vs_market_pct"])

    positive = 0
    for _ in range(1000):
        idx = rng.choice(len(df), size=min(1000, len(df)), replace=False)
        p = rng.uniform(P_MIN, P_MAX, len(idx))
        s = (m[idx] - y[idx]) ** 2 - (p - y[idx]) ** 2
        positive += int(s.mean() > 0)

    by_cp = {int(c): round(float(skill(g.market, g.formula, g.y.to_numpy())), 2)
             for c, g in df.groupby("checkpoint")}
    out = {"rounds": int(df["round"].nunique()), "predictions": int(len(df)),
           "up_rate": round(float(y.mean()), 4), "miners": table,
           "random_miners_with_positive_skill_of_1000": positive,
           "market_skill_vs_formula_by_checkpoint_pct": by_cp}
    print(json.dumps(out, indent=1))
    print("\n| Miner | Brier | Skill vs formula | Skill vs market | Edge5 score (worse of the two) |"
          "\n|---|---|---|---|---|")
    for name, v in table.items():
        print(f"| {name} | {v['brier']:.3f} | {v['skill_vs_formula_pct']:+.1f}% | "
              f"{v['skill_vs_market_pct']:+.1f}% | {v['edge5_pct']:+.1f}% |")
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(out, fh, indent=1)


if __name__ == "__main__":
    main()
