import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ignition_backtest as ig  # noqa: E402
import regime_ignition_backtest as rg  # noqa: E402

DAY = 86400


def _coin(days, closes_by_day, start_day=20000, seed=0):
    """5-minute bars whose price drifts linearly through the given daily closes."""
    rng = np.random.default_rng(seed)
    n = days * 288
    t = start_day * DAY + np.arange(n) * ig.BAR
    knots = np.concatenate(([closes_by_day[0]], closes_by_day))
    c = np.interp(np.arange(n) / 288.0, np.arange(len(knots)) , knots) * (1 + rng.normal(0, 1e-4, n))
    o = np.concatenate(([c[0]], c[:-1]))
    return dict(t=t, o=o, h=np.maximum(o, c) * 1.0002, l=np.minimum(o, c) * 0.9998, c=c, v=np.full(n, 1e8))


def test_regime_uses_only_completed_daily_closes_and_matches_sma20_rule():
    # 30 flat days at 100 then a jump to 120 on day 31; regime must turn on only after day 31 has completed
    closes = [100.0] * 30 + [120.0] * 10
    g = _coin(40, closes)
    r = rg.regime_mask(g)
    d0 = g["t"][0]
    bar_of = lambda day, hhmm: int(((day * DAY) + hhmm - (d0 % DAY if False else 0)) // ig.BAR)  # noqa: E731
    # during day 31 (index 30) the last completed day is day 30 (index 29, close ~100 vs SMA ~100): still off
    mid_day31 = 30 * 288 + 100
    assert not r[mid_day31]
    # after day 31 completes (first bar of day 32) the last completed close ~120 > SMA(20) of closes -> on
    assert r[31 * 288 + 1]
    assert not r[:20 * 288 - 1].any()  # fewer than 20 completed days (the 20th completes at the last bar of day 20)


def test_regime_never_looks_ahead():
    rng = np.random.default_rng(3)
    closes = list(100 * np.cumprod(1 + rng.normal(0, 0.03, 80)))
    g = _coin(80, closes)
    cut = 55 * 288
    full = rg.regime_mask(g)
    part = rg.regime_mask({k: v[:cut] for k, v in g.items()})
    assert np.array_equal(full[:cut], part)


def test_filter_only_removes_entries_and_blocks_downtrends():
    down = [200.0 * 0.99 ** k for k in range(60)]
    g = _coin(60, down, seed=4)
    f = ig.features(g)
    raw = ig.entry_mask("E1", dict(r=3), "KRW-X", g, f, None)
    reg = rg.regime_mask(g)
    assert not reg[30 * 288:].any()  # a steady decline never turns the filter on
    assert not (raw & reg).any()
    assert ((raw & reg) <= raw).all()
