"""Optional filters A-J, each evaluated independently on hand-built snapshots."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from algotrade.config import ChargesConfig
from algotrade.models import Candle, Tick
from algotrade.strategies.mtf_adx.conditions import BuyRules, confirmed_pivots
from algotrade.strategies.mtf_adx.filters import FilterContext, evaluate_all, filter_a, filter_b, filter_c, \
    filter_d, filter_e, filter_f, filter_g, filter_h, filter_i, filter_j
from algotrade.strategies.mtf_adx.params import parse_params

from .conftest import ist
from .mtf_fixtures import INST, SETUP_START, good_2m, good_5m, good_15m, snap


def hist_2m(n=10, step=0.1, base=99.0):
    """n rising 2m snapshots ending with the standard [prev, setup] pair."""
    out = []
    start = SETUP_START - timedelta(minutes=2 * (n + 1))
    for i in range(n):
        p = base + i * step
        out.append(snap(start + timedelta(minutes=2 * i), 2, p, p + 0.3, p - 0.3, p + 0.1, volume=1000,
                        sma20=99.0 + i * 0.05, sma200=95.0, adx=22.0, plus_di=24.0, minus_di=15.0, atr=0.8,
                        vwap=98.0 + i * 0.05, vol_sma20=1000.0))
    return out + good_2m()


def ctx(**kw) -> FilterContext:
    p = kw.pop("p", parse_params({}))
    s2 = kw.pop("s2", hist_2m())
    setup = s2[-1]
    base = dict(rules=BuyRules(p), p=p, instrument=INST, quantity=1, setup=setup, trigger=setup.open,
                stop=round(setup.low - 0.05, 2), entry_price=setup.open + 0.05, s2=s2, s5=good_5m(), s15=good_15m(),
                now=SETUP_START + timedelta(minutes=2, seconds=60),
                forming2=Candle(0, 2, SETUP_START + timedelta(minutes=2), 100.3, 101.1, 100.3, 101.05, 1000),
                tick=Tick(0, 101.05, SETUP_START, 0, None, 101.0, 101.05, 5000, 5000), charges=ChargesConfig(),
                session_open="09:15")
    base.update(kw)
    return FilterContext(**base)


def test_a_di_alignment():
    assert filter_a(ctx()).passed
    s5 = good_5m()
    s5[-1] = replace(s5[-1], plus_di=10.0)
    assert not filter_a(ctx(s5=s5)).passed


def test_b_sma_rising_three_candles():
    assert filter_b(ctx()).passed
    s2 = hist_2m()
    s2[-3] = replace(s2[-3], sma20=200.0)
    assert not filter_b(ctx(s2=s2)).passed


def test_c_candle_size_and_stop_bounds():
    # setup range 1.1 vs ATR 0.8 -> 1.375 ATR: inside [0.5, 1.5]
    assert filter_c(ctx()).passed
    s2 = hist_2m()
    s2[-1] = replace(s2[-1], atr=0.5)  # 2.2 ATR: too large
    assert not filter_c(ctx(s2=s2, setup=s2[-1])).passed
    s2 = hist_2m()
    s2[-1] = replace(s2[-1], atr=4.0)  # 0.275 ATR: too small
    assert not filter_c(ctx(s2=s2, setup=s2[-1])).passed


def test_d_controlled_extension_and_entry_distance():
    assert filter_d(ctx()).passed
    far = ctx(entry_price=100.2 + 1.6 * 0.8)  # entry > 1.5 ATR above SMA20
    assert not filter_d(far).passed
    # SMA20 far below candle and 15m ADX strong but NOT rising -> base limit applies
    s2 = hist_2m()
    s2[-1] = replace(s2[-1], sma20=99.4)  # distance 0.7 > 0.5*0.8
    s15 = good_15m(adx=35.0, adx_prev=36.0)
    assert not filter_d(ctx(s2=s2, setup=s2[-1], s15=s15, entry_price=100.5)).passed
    s15 = good_15m(adx=35.0, adx_prev=34.0)  # strong AND rising -> 1.0 ATR allowed
    assert filter_d(ctx(s2=s2, setup=s2[-1], s15=s15, entry_price=100.5)).passed


def test_e_vwap():
    assert filter_e(ctx()).passed
    assert not filter_e(ctx(entry_price=99.0)).passed  # below VWAP
    s2 = hist_2m()
    s2[-2] = replace(s2[-2], vwap=99.9)  # VWAP not rising
    assert not filter_e(ctx(s2=s2)).passed


def test_f_ma_separation():
    assert filter_f(ctx()).passed  # (100.2-95.1)/0.8 >> 0.5
    s2 = hist_2m()
    s2[-1] = replace(s2[-1], sma200=100.0)
    assert not filter_f(ctx(s2=s2)).passed


def test_g_reward_space():
    assert filter_g(ctx()).passed  # no resistance above entry
    s2 = hist_2m()
    # confirmed swing high just above entry (2 lower highs either side, last 2 candles excluded)
    i = len(s2) - 6
    s2[i] = replace(s2[i], high=101.5)
    res = filter_g(ctx(s2=s2))
    assert not res.passed and res.detail["resistance"] == 101.5
    s2[i] = replace(s2[i], high=110.0)
    assert filter_g(ctx(s2=s2)).passed


def test_confirmed_pivots_never_use_last_k_candles():
    s2 = hist_2m()
    s2[-1] = replace(s2[-1], high=500.0)
    highs, _ = confirmed_pivots(s2, 2)
    assert all(h != 500.0 for _, h in highs)


def test_h_volume_projection():
    assert filter_h(ctx()).passed  # 1000 in 60s -> 2000 projected vs avg 1000
    early = ctx(forming2=Candle(0, 2, SETUP_START + timedelta(minutes=2), 100.3, 101.1, 100.3, 101.05, 200))
    assert not filter_h(early).passed  # 200 in 60s -> 400 projected
    s2 = hist_2m()
    s2[-1] = replace(s2[-1], volume=5000)  # climactic setup candle
    assert not filter_h(ctx(s2=s2, setup=s2[-1])).passed


def test_i_market_structure():
    assert not filter_i(ctx()).passed  # monotonic series: no confirmed pivots
    s2 = []
    start = SETUP_START - timedelta(minutes=60)
    path = [100, 101, 102, 101, 100.5, 101.5, 103, 102, 101.5, 102.5, 104, 103.5, 103, 103.6, 104.2]
    for i, p in enumerate(path):
        s2.append(snap(start + timedelta(minutes=2 * i), 2, p, p + 0.2, p - 0.2, p, sma20=100, sma200=95, adx=22,
                       plus_di=24, minus_di=15, atr=0.8))
    assert filter_i(ctx(s2=s2, setup=s2[-1])).passed


def test_j_liquidity():
    p = parse_params({"filters": {"j_min_avg_volume": 500, "j_max_charges_r": 5.0, "j_max_spread_pct": 0.1}})
    assert filter_j(ctx(p=p)).passed
    wide = Tick(0, 101.05, SETUP_START, 0, None, 100.8, 101.1, 5000, 5000)
    assert not filter_j(ctx(p=p, tick=wide)).passed
    thin = Tick(0, 101.05, SETUP_START, 0, None, 101.0, 101.05, 5000, 3)
    assert not filter_j(ctx(p=p, tick=thin)).passed
    assert not filter_j(ctx(p=p, tick=None)).passed  # no quote -> fails closed
    # default charges limit: 1 share with ~1 rupee risk cannot pass (charges ~ 0.1-0.2 R or more)
    res = filter_j(ctx(p=parse_params({"filters": {"j_min_avg_volume": 500, "j_max_charges_r": 0.05}})))
    assert not res.passed and res.detail["charges_r"] > 0.05


def test_filter_exception_fails_closed():
    res = evaluate_all(ctx(s15=[]))
    assert res["D"].passed is False and "error" in res["D"].detail
