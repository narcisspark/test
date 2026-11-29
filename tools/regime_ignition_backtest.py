#!/usr/bin/env python3.11
"""Daily-SMA(20) regime filter + ignition entries + flow-based exits on Upbit 5-minute bars
(pre-registered in docs/regime-ignition-research.md). Reuses the entry/exit machinery of
tools/ignition_backtest.py. Research only; places no orders.

Usage: python3.11 tools/regime_ignition_backtest.py --data data/upbit5m [--open-holdout]
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

import ignition_backtest as ig

COST = ig.COST
FILTERED_ENTRIES = [("E1", dict(r=3)), ("E1", dict(r=5)), ("E2", {}), ("E3", {})]
VARIANTS = [(e, ep, x, xp) for e, ep in FILTERED_ENTRIES for x, xp in ig.EXITS]  # 12
MIN_TRAIN_TRADES = 60


def regime_mask(g: dict, n: int = 20) -> np.ndarray:
    """True at each 5-minute bar close if the last COMPLETED UTC daily close is above the mean of the last n
    completed daily closes (the same rule as the SMA(20) paper-trading strategy)."""
    d = ig.resample(g, 86400)
    c = d["C"]
    sma = np.full(len(c), np.nan)
    if len(c) >= n:
        cs = np.cumsum(np.insert(c, 0, 0.0)); sma[n - 1:] = (cs[n:] - cs[:-n]) / n
    c_at, s_at = ig._at(c, d["last"]), ig._at(sma, d["last"])
    return np.isfinite(s_at) & (c_at > s_at)


def run_variant(g: dict, f: dict, mask: np.ndarray, xkind: str, xp: dict, regime: np.ndarray | None) -> list[dict]:
    ent = mask if regime is None else (mask & regime)
    return ig.simulate(g, f, ent, xkind, xp)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/upbit5m")
    ap.add_argument("--open-holdout", action="store_true")
    ap.add_argument("--out", default="outputs/regime-ignition/report.json")
    a = ap.parse_args()
    coins = ig.load(Path(a.data))
    a0, b, c, d = ig.split_bounds(coins)
    day = lambda x: datetime.fromtimestamp(x * 86400, tz=timezone.utc).date().isoformat()  # noqa: E731
    print(f"coins={sorted(coins)} train {day(a0)}~{day(b - 1)} val {day(b)}~{day(c - 1)} holdout {day(c)}~ (hidden={not a.open_holdout})", flush=True)
    feats = {m: ig.features(g) for m, g in coins.items()}
    btc = (coins["KRW-BTC"], feats["KRW-BTC"]) if "KRW-BTC" in coins else None
    regime = {m: regime_mask(g) for m, g in coins.items()}
    for lo, hi, name in ((a0, b, "train"), (b, c, "val")):
        share = np.mean([r[(coins[m]["t"] >= lo * 86400) & (coins[m]["t"] < hi * 86400)].mean() for m, r in regime.items()])
        print(f"regime ON share ({name}): {share:.1%}")
    masks = {(m, e, json.dumps(ep)): ig.entry_mask(e, ep, m, coins[m], feats[m], btc) for m in coins for e, ep in FILTERED_ENTRIES}
    rows = []
    for e, ep, x, xp in VARIANTS:
        key = json.dumps(ep)
        tf = {m: run_variant(coins[m], feats[m], masks[(m, e, key)], x, xp, regime[m]) for m in coins}
        tu = {m: run_variant(coins[m], feats[m], masks[(m, e, key)], x, xp, None) for m in coins}
        rows.append(dict(entry=e, entry_params=ep, exit=x, exit_params=xp,
                         train=ig.summarize(tf, COST, a0, b, len(coins)), train_2x=ig.summarize(tf, 2 * COST, a0, b, len(coins)),
                         train_nofilter=ig.summarize(tu, COST, a0, b, len(coins)), _tf=tf))
    rows.sort(key=lambda r: -(r["train"].get("mean_bp", -1e9) - r["train"].get("se_bp", 0)))
    print(f"\nvariants tried={len(VARIANTS)}; train ranking by (mean - 1SE), net of {2 * COST:.2%} round trip (filtered | same rule without filter):")
    for r in rows:
        nf = r["train_nofilter"]
        nf_s = f"n={nf['n']} mean={nf['mean_bp']:+.1f}bp" if nf.get("n") else "no trades"
        print(f"  {r['entry']}{r['entry_params'] or ''} + {r['exit']}{r['exit_params'] or ''}: {ig.fmt(r['train'])} | 2x {r['train_2x'].get('mean_bp', 0):+.1f}bp || nofilter {nf_s}")
    report = dict(variants_tried=len(VARIANTS), cost_per_side=COST,
                  train_ranking=[{k: v for k, v in r.items() if not k.startswith("_")} for r in rows])
    ok_train = [r for r in rows if r["train"].get("n", 0) >= MIN_TRAIN_TRADES and r["train"]["mean_bp"] - r["train"]["se_bp"] > 0
                and r["train_2x"].get("mean_bp", -1) > 0]
    if not ok_train:
        print(f"\nno variant passed the train filters (n>={MIN_TRAIN_TRADES}, mean-1SE>0, 2x-cost mean>0)")
    else:
        ch = ok_train[0]
        v, v2 = ig.summarize(ch["_tf"], COST, b, c, len(coins)), ig.summarize(ch["_tf"], 2 * COST, b, c, len(coins))
        ok = v.get("n", 0) >= 30 and v2.get("mean_bp", -1) > 0 and v.get("portfolio_return", -1) > 0
        print(f"\nCHOSEN {ch['entry']}{ch['entry_params']} + {ch['exit']}{ch['exit_params']}\n  val    : {ig.fmt(v)}\n  val 2x : {ig.fmt(v2)}\n  -> validation {'PASS' if ok else 'fail'}")
        report["chosen"] = dict(entry=ch["entry"], entry_params=ch["entry_params"], exit=ch["exit"], exit_params=ch["exit_params"],
                                val=v, val_2x=v2, passes_validation=ok)
        if a.open_holdout:
            if not ok:
                print("  holdout stays closed: validation failed")
            else:
                h, h2 = ig.summarize(ch["_tf"], COST, c, d, len(coins)), ig.summarize(ch["_tf"], 2 * COST, c, d, len(coins))
                okh = h.get("n", 0) >= 30 and h2.get("mean_bp", -1) > 0 and h.get("portfolio_return", -1) > 0
                print(f"  HOLDOUT   : {ig.fmt(h)}\n  HOLDOUT 2x: {ig.fmt(h2)}\n  buy&hold  : {ig.buyhold(coins, c, d):+.1%}\n  -> holdout {'PASS' if okh else 'fail'}")
                report["holdout"] = dict(strategy=h, strategy_2x=h2, buy_and_hold=ig.buyhold(coins, c, d), passes=okh)
    out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str))
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
