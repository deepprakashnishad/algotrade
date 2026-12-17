"""End-to-end wiring of MTF_ADX_PULLBACK through the app with the PAPER broker:
setup -> live-break entry -> broker-side protective SL -> stop -> journal ->
per-stock progress; lifecycle commands; persistence across restart; the
dashboard's CSRF token; shadow isolation; entry modes; replay; reports."""

from __future__ import annotations

import json
import urllib.request
from datetime import timedelta

import pytest

from algotrade.dashboard import Dashboard
from algotrade.execution.engine import PosState
from algotrade.indicators import IndicatorSeries, SMA, WilderDMI
from algotrade.models import OrderType, Side, Tick
from algotrade.replay import run_replay
from algotrade.strategies.mtf_adx import MtfAdxPullbackStrategy
from algotrade.strategies.mtf_adx.params import VariantConfig, parse_params
from algotrade import reports
from algotrade.journal import StockProgress, StrategyDB

from .conftest import RELIANCE, Harness, ist, make_cfg
from .mtf_fixtures import SETUP_START, TOK, FakeView, evaluate, forming, good_2m, good_5m, good_15m, make_setup, \
    shadow_runner, tick, trigger_entry
from .strategy_fixtures import by_timeframe, minute_candles, trading_days


class FixedSeries:
    def __init__(self, snaps):
        self.snapshots = list(snaps)
        self.count = 999

    def update(self, c):
        return None

    def last(self, k=1):
        return self.snapshots[-k:]

    @property
    def latest(self):
        return self.snapshots[-1]


def mtf_harness(tmp_path, enabled=True, shadow=False):
    cfg = make_cfg(data_dir=str(tmp_path), instruments=[
        {"symbol": "NSE:RELIANCE", "timeframes": [1, 2, 5, 15], "quantity": 1},
        {"symbol": "NSE:INFY", "timeframes": [1], "quantity": 5},
        {"symbol": "NSE:NIFTY 50", "timeframes": [1, 3], "quantity": 1, "options_name": "NIFTY", "strike_step": 50},
    ])
    h = Harness(tmp_path, cfg, start=ist(10, 1, 2))
    params = {"watchlist": [{"symbol": "NSE:RELIANCE", "enabled": enabled}], "db_path": str(tmp_path / "s.sqlite"),
              "shadow_enabled": shadow}
    strat = MtfAdxPullbackStrategy("mtf", [RELIANCE.token], params)
    h.app.add_strategy(strat)
    h.app.strategies.start()
    strat.series[RELIANCE.token] = {2: FixedSeries(good_2m()), 5: FixedSeries(good_5m()), 15: FixedSeries(good_15m())}
    strat.ready = lambda t: True
    strat._dirty.add(RELIANCE.token)
    strat.on_batch_end(h.app.strategies.context("mtf"))
    return h, strat


def test_real_trade_end_to_end_with_protective_stop(tmp_path):
    h, strat = mtf_harness(tmp_path)
    st = strat.real.stocks[RELIANCE.token]
    assert st.phase == "SETUP" and st.setup.trigger == 101.0
    h.tick(RELIANCE, 100.6)  # trigger candle opens below the trigger
    h.tick(RELIANCE, 101.05)  # crosses up while green
    h.tick(RELIANCE, 101.05)
    [p] = h.engine.active()
    assert p.strategy == "mtf" and p.open_qty == 1 and p.side is Side.BUY
    sl = [o for o in h.broker.orders.values() if o.req.order_type is OrderType.SL]
    assert len(sl) == 1 and sl[0].req.trigger_price == pytest.approx(100.05)
    assert st.phase == "IN_TRADE"
    h.advance(6)
    h.tick(RELIANCE, 100.0)  # stop
    h.advance(5)
    h.tick(RELIANCE, 100.0)
    assert p.state is PosState.CLOSED
    assert st.phase == "IDLE"
    prog = strat.progress[RELIANCE.token]
    assert prog.completed == 1 and prog.status == "TESTING"
    strat.db.flush()
    rows = strat.db.query("SELECT * FROM trades WHERE mode='REAL'")
    assert rows and rows[0]["exit_reason"] == "STOP_LOSS" and rows[0]["qty"] == 1
    h.risk_store.close()


def test_disabled_stock_never_trades_for_real(tmp_path):
    h, strat = mtf_harness(tmp_path, enabled=False)
    h.tick(RELIANCE, 100.6)
    h.tick(RELIANCE, 101.05)
    assert not h.engine.active() and not h.broker.orders
    rows = (strat.db.flush(), strat.db.query("SELECT * FROM setups WHERE variant='V0-REAL'"))[1]
    assert any("STOCK_DISABLED" in r["reasons"] for r in rows)
    h.risk_store.close()


def test_trade_quota_review_and_approval_persist(tmp_path):
    h, strat = mtf_harness(tmp_path)
    ctx = h.app.strategies.context("mtf")
    for _ in range(10):
        strat._completed(RELIANCE.token)
    prog = strat.progress[RELIANCE.token]
    assert prog.status == "REVIEW_PENDING"
    assert prog.real_entries_allowed == (False, "REVIEW_PENDING")
    with pytest.raises(ValueError):
        strat.on_command(ctx, "set_quantity", {"token": RELIANCE.token, "quantity": 2})  # testing cap is 1
    # restart: counts survive
    strat2 = MtfAdxPullbackStrategy("mtf2", [RELIANCE.token], {"db_path": str(tmp_path / "s.sqlite"),
                                                                "shadow_enabled": False})
    strat2.configure_runtime({"run_mode": "paper"})
    strat2.on_start(ctx)
    assert strat2.progress[RELIANCE.token].completed == 10
    assert strat2.progress[RELIANCE.token].status == "REVIEW_PENDING"
    out = strat2.on_command(ctx, "approve", {"token": RELIANCE.token})
    assert out["status"] == "APPROVED" and out["trade_limit"] == 20
    assert strat2.progress[RELIANCE.token].real_entries_allowed == (True, "")
    with pytest.raises(ValueError):
        strat2.on_command(ctx, "approve", {"token": RELIANCE.token})  # only from REVIEW_PENDING
    h.risk_store.close()


def test_unfilled_entry_does_not_count(tmp_path):
    h, strat = mtf_harness(tmp_path)
    h.broker.fills_enabled = False
    h.tick(RELIANCE, 100.6)
    h.tick(RELIANCE, 101.05)
    h.advance(15)  # entry timeout -> cancelled
    h.tick(RELIANCE, 101.0)
    assert not h.engine.active()
    assert strat.progress[RELIANCE.token].completed == 0
    h.risk_store.close()


def test_rejected_entry_does_not_count(tmp_path):
    h, strat = mtf_harness(tmp_path)
    h.broker.reject_next = ["RMS: margin"]
    h.tick(RELIANCE, 100.6)
    h.tick(RELIANCE, 101.05)
    h.tick(RELIANCE, 101.0)
    assert not h.engine.active()
    assert strat.progress[RELIANCE.token].completed == 0
    h.risk_store.close()


def test_data_gap_invalidates_setup_and_blocks_new_ones(tmp_path):
    h, strat = mtf_harness(tmp_path)
    ctx = h.app.strategies.context("mtf")
    strat.on_data_gap(ctx, RELIANCE.token, 2, 1)
    assert strat.real.stocks[RELIANCE.token].phase == "IDLE"
    assert strat.real.stocks[RELIANCE.token].degraded == "GAP"
    h.tick(RELIANCE, 100.6)
    h.tick(RELIANCE, 101.05)
    assert not h.engine.active()
    h.risk_store.close()


def test_dashboard_requires_token(tmp_path):
    h, strat = mtf_harness(tmp_path)
    d = Dashboard(h.app, "mtf", str(tmp_path / "s.sqlite"), "paper", port=0)
    d.start()
    try:
        port = d.server.server_address[1]
        url = f"http://127.0.0.1:{port}/api/stock/{RELIANCE.token}/disable"
        req = urllib.request.Request(url, data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 403
        assert strat.progress[RELIANCE.token].enabled
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read().decode()
        assert d.token not in page  # the page reads it from /api/session
        assert d.server.server_address[0] == "127.0.0.1"
    finally:
        d.stop()
        h.risk_store.close()


# ------------------------------------------------------------------- shadow
def test_shadow_variants_are_isolated():
    v = FakeView()
    base = shadow_runner(VariantConfig("V0"))
    strict = shadow_runner(VariantConfig("V2", filters=("J",)))  # liquidity filter fails on tiny depth
    for r in (base, strict):
        make_setup(r, v)
    forming(v, TOK, 100.3)
    for px in (100.9, 101.05):
        t = tick(v, TOK, px, bid=px - 0.05, ask=px + 0.05)
        t.ask_qty = 1
        for r in (base, strict):
            r.on_tick(TOK, t, v)
    assert base.st(TOK).phase == "IN_TRADE"
    assert strict.st(TOK).phase == "IDLE" and not strict.exec.pos
    assert base.exec is not strict.exec


def test_close_confirmation_mode():
    v = FakeView()
    r = shadow_runner(VariantConfig("E1", entry_mode="CLOSE_CONFIRMATION"))
    make_setup(r, v)
    forming(v, TOK, 100.3)
    r.on_tick(TOK, tick(v, TOK, 101.05, SETUP_START + timedelta(minutes=2, seconds=30)), v)
    assert not r.exec.pos  # live break is ignored in this mode
    v.append_2m(TOK, 100.3, 101.3, 100.25, 101.2)  # bullish, closes above trigger, low above setup low
    r.on_2m_close(TOK, evaluate(r, v), v)
    assert r.st(TOK).setup.state == "CONFIRMED"
    r.on_tick(TOK, tick(v, TOK, 101.25, SETUP_START + timedelta(minutes=4, seconds=2)), v)
    assert r.st(TOK).phase == "IN_TRADE"


def test_confirm_and_retest_limit_and_expiry():
    v = FakeView()
    r = shadow_runner(VariantConfig("E2", entry_mode="CONFIRM_AND_RETEST"))
    make_setup(r, v)
    v.append_2m(TOK, 100.3, 101.3, 100.25, 101.2)
    r.on_2m_close(TOK, evaluate(r, v), v)
    assert r.st(TOK).phase == "ENTRY_PENDING"
    r.on_tick(TOK, tick(v, TOK, 101.4, bid=101.35, ask=101.45), v)
    assert r.st(TOK).phase == "ENTRY_PENDING"
    r.on_tick(TOK, tick(v, TOK, 100.95, bid=100.9, ask=101.0), v)  # retest of the setup open
    assert r.st(TOK).phase == "IN_TRADE" and r.st(TOK).trade.entry_price <= 101.0
    # expiry on a second variant
    v2 = FakeView()
    r2 = shadow_runner(VariantConfig("E2", entry_mode="CONFIRM_AND_RETEST"))
    make_setup(r2, v2)
    v2.append_2m(TOK, 100.3, 101.3, 100.25, 101.2)
    r2.on_2m_close(TOK, evaluate(r2, v2), v2)
    r2.on_tick(TOK, tick(v2, TOK, 101.5, v2.now() + timedelta(seconds=300), bid=101.45, ask=101.55), v2)
    assert r2.st(TOK).phase == "IDLE" and not r2.exec.pos


# ------------------------------------------------------------------ replay
def _replay_data(days=6, seed=11):
    d = trading_days(SETUP_START.date(), days)
    return {"AAA": minute_candles(1, d, seed=seed, drift=0.03), "BBB": minute_candles(2, d, seed=seed + 1, drift=0.03)}


def test_replay_is_deterministic():
    p = parse_params({"indicators": {"min_candles_2m": 220, "min_candles_5m": 60, "min_candles_15m": 30}})
    a = run_replay(_replay_data(), p, variants=[])
    b = run_replay(_replay_data(), p, variants=[])
    strip = lambda rows: [{k: v for k, v in r.items() if k not in ("trade_id",)} for r in rows]
    assert strip(a.trades) == strip(b.trades)


def test_replay_has_no_look_ahead():
    """Trades that closed before a cut-off must be identical whether or not the
    data after the cut-off exists."""
    p = parse_params({"indicators": {"min_candles_2m": 220, "min_candles_5m": 60, "min_candles_15m": 30}})
    full = _replay_data()
    cut = sorted({c.start.date() for c in full["AAA"]})[-2]
    cutoff = ist(13, 0, day=cut)
    part = {k: [c for c in v if c.start < cutoff] for k, v in full.items()}
    A = run_replay(full, p, variants=[], oos_fraction=0)
    B = run_replay(part, p, variants=[], oos_fraction=0)
    key = lambda r: (r["symbol"], r["entry_ts"], r["exit_ts"], r["exit_price"], r["exit_reason"])
    early_a = sorted(key(r) for r in A.trades if r["exit_ts"] and r["exit_ts"] < cutoff.isoformat())
    early_b = sorted(key(r) for r in B.trades if r["exit_ts"] and r["exit_ts"] < cutoff.isoformat())
    assert early_a == early_b


def test_replay_ambiguous_bar_is_discarded():
    from algotrade.models import Candle
    v = FakeView()
    r = shadow_runner()
    make_setup(r, v)
    forming(v, TOK, 100.3)
    v.set_now(SETUP_START + timedelta(minutes=2))
    bar = Candle(TOK, 1, SETUP_START + timedelta(minutes=2), 100.3, 101.5, 100.0, 101.2, 100, True)
    r.on_bar(TOK, bar, 100.3, v)  # breaches the setup low AND crosses the trigger: order unknown
    assert r.st(TOK).phase == "IDLE" and not r.exec.pos


def test_replay_stop_and_target_in_one_bar_assumes_stop():
    from algotrade.models import Candle
    v = FakeView()
    r = shadow_runner(VariantConfig("X", exit_mode="FIXED_3R"))
    make_setup(r, v)
    trigger_entry(r, v)
    pol = r.st(TOK).trade.policy
    bar = Candle(TOK, 1, v.now(), pol.entry, pol.level(3) + 0.5, pol.stop - 0.5, pol.entry, 100, True)
    r.st(TOK)  # in trade
    r._manage(r.st(TOK), bar.high, bar.low, v.now(), v, bar_open=bar.open)
    assert r.closed[0]["exit_reason"] == "STOP_LOSS" and r.closed[0]["ambiguous"] == 1
    assert r.closed[0]["mfe_r"] >= 3.0


# ------------------------------------------------------------------ reports
def _row(net, r, gross=None, **kw):
    base = {"net_pnl": net, "gross_pnl": gross if gross is not None else net + 0.5, "net_r": r, "gross_r": r,
            "charges": 0.5, "exit_ts": kw.pop("ts", "2026-12-16T10:00"), "mfe_r": 1, "mae_r": -0.5,
            "duration_s": 60, "reached_1r": 1}
    base.update(kw)
    return base


def test_report_metrics_win_definition_and_breakeven():
    rows = [_row(3.0, 3.0), _row(-1.0, -1.0), _row(0.0, 0.0, gross=1.0), _row(-1.0, -1.0)]
    m = reports.metrics(rows)
    assert m["wins"] == 1 and m["losses"] == 2 and m["breakeven"] == 1
    assert m["win_rate"] == 0.25
    assert m["gross_win_rate"] == 0.5  # the net-zero trade (gross +1.0) counts as a gross win, not a net win
    assert m["realized_rr"] == 3.0
    assert m["max_consecutive_losses"] == 1
    assert m["sample_warning"] is True


def test_indicators_match_talib_reference():
    talib = pytest.importorskip("talib")
    import numpy as np
    d = trading_days(SETUP_START.date(), 3)
    c2 = by_timeframe(minute_candles(1, d, seed=3))[2]
    dmi = WilderDMI(14)
    sma = SMA(20)
    out = [dmi.update(c.high, c.low, c.close) for c in c2]
    s = [sma.update(c.close) for c in c2]
    h, l, cl = (np.array([getattr(c, k) for c in c2], dtype=float) for k in ("high", "low", "close"))
    ref = {"adx": talib.ADX(h, l, cl, 14), "pdi": talib.PLUS_DI(h, l, cl, 14), "mdi": talib.MINUS_DI(h, l, cl, 14),
           "atr": talib.ATR(h, l, cl, 14), "sma": talib.SMA(cl, 20)}
    for i in range(60, len(c2)):
        adx, pdi, mdi, atr = out[i]
        assert adx == pytest.approx(ref["adx"][i], abs=1e-9)
        assert pdi == pytest.approx(ref["pdi"][i], abs=1e-9)
        assert mdi == pytest.approx(ref["mdi"][i], abs=1e-9)
        assert atr == pytest.approx(ref["atr"][i], abs=1e-9)
        assert s[i] == pytest.approx(ref["sma"][i], abs=1e-9)


def test_wilder_hand_values_and_warmup():
    dmi = WilderDMI(3)
    outs = [dmi.update(h, l, c) for h, l, c in
            [(10, 9, 9.5), (11, 9.5, 10.5), (12, 10.5, 11.5), (13, 11.5, 12.5), (14, 12.5, 13.5), (15, 13.5, 14.5),
             (16, 14.5, 15.5)]]
    assert outs[0][0] is None  # nothing on the first candle
    ready = [i for i, o in enumerate(outs) if o[0] is not None]
    assert ready and ready[0] == 2 * 3 - 1  # ADX first available after 2n-1 candles
    _, pdi, mdi, _ = outs[-1]
    assert pdi > 0 and mdi == 0  # steady up-moves: no minus DM


def test_series_ignores_incomplete_duplicate_and_out_of_order_candles():
    from algotrade.models import Candle
    ser = IndicatorSeries(2)
    c1 = Candle(1, 2, ist(10, 0), 1, 2, 0.5, 1.5, 10, True)
    assert ser.update(c1) is not None
    assert ser.update(c1) is None
    assert ser.update(Candle(1, 2, ist(9, 58), 1, 2, 0.5, 1.5, 10, True)) is None
    assert ser.update(Candle(1, 2, ist(10, 2), 1, 2, 0.5, 1.5, 10, False)) is None
    assert ser.count == 1


def test_store_drops_out_of_order_ticks(h):
    t1 = Tick(RELIANCE.token, 2500.0, ist(9, 31), 1)
    t0 = Tick(RELIANCE.token, 2400.0, ist(9, 30, 30), 2)  # older exchange time, received later
    h.app.post_ticks([t1, t0])
    h.app.step()
    assert h.store.ltp(RELIANCE.token) == 2500.0
    assert h.store.out_of_order >= 1


def test_write_all_reports_are_utf8(tmp_path):
    row = _row(3.0, 3.0, mode="REPLAY", variant="V0", symbol="TEST",
               entry_mode="T1", exit_mode="STOP", details={})
    paths = reports.write_all([row], tmp_path)
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "⚠ small sample" in summary
    assert all(p.exists() for p in paths)


def test_dashboard_phase1_api(tmp_path):
    h, _ = mtf_harness(tmp_path)
    replay_dir = tmp_path / "replay"
    replay_dir.mkdir()
    (replay_dir / "replay.sqlite").touch()
    (replay_dir / "summary.md").write_text("Replay summary ⚠", encoding="utf-8")
    d = Dashboard(h.app, "mtf", str(tmp_path / "api.sqlite"), "paper", port=0,
                  replay_dir=str(replay_dir))
    d.start()
    try:
        port = d.server.server_address[1]
        base = f"http://127.0.0.1:{port}"

        health = json.loads(urllib.request.urlopen(base + "/api/health", timeout=5).read())
        assert health["database"]["ready"]

        reports_api = json.loads(urllib.request.urlopen(base + "/api/reports", timeout=5).read())
        assert any(r["filename"] == "summary.md" for r in reports_api["items"])

        replays = json.loads(urllib.request.urlopen(base + "/api/replays", timeout=5).read())
        assert replays["items"][0]["summary_available"] is True

        trades = json.loads(urllib.request.urlopen(base + "/api/trades?limit=10&offset=0", timeout=5).read())
        assert trades["items"] == []
        assert trades["total"] == 0
        assert trades["limit"] == 10
        assert trades["offset"] == 0

        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(base + "/api/trades?limit=nope", timeout=5)
        assert exc.value.code == 400

        summary = urllib.request.urlopen(base + "/reports/summary.md", timeout=5).read().decode("utf-8")
        assert "Results marked SHADOW or REPLAY" in summary
    finally:
        d.stop()


def test_load_csv_deduplicates_timestamps(tmp_path):
    from algotrade.replay import load_csv
    csv_path = tmp_path / "TEST.csv"
    csv_path.write_text(
        "date,open,high,low,close,volume\n"
        "2026-12-07 09:15:00,100,101,99,100,10\n"
        "2026-12-07 09:15:00,100,102,98,101,20\n"
        "2026-12-07 09:16:00,101,103,100,102,30\n",
        encoding="utf-8")
    bars = load_csv(csv_path, 123)
    assert len(bars) == 2
    assert bars[0].high == 102 and bars[0].volume == 20


def test_clear_replay_preserves_non_replay_rows(tmp_path):
    db = StrategyDB(str(tmp_path / "clear.sqlite"), "replay")
    db.journal_trade({"trade_id": "replay-row", "run_mode": "replay"})
    db.journal_trade({"trade_id": "paper-row", "run_mode": "paper"})
    db.flush()
    db.clear_replay()
    assert [r["trade_id"] for r in db.query("SELECT trade_id FROM trades")] == ["paper-row"]
    db.close()


def test_trading_profile_defaults_and_validation():
    from algotrade.timeframes import DEFAULT_PROFILES, TradingProfile, Timeframe

    assert DEFAULT_PROFILES["scalping"].roles == {
        "TREND": Timeframe("15m"), "PULLBACK": Timeframe("5m"), "EXECUTION": Timeframe("2m")
    }
    with pytest.raises(ValueError):
        TradingProfile("bad", Timeframe("5m"), Timeframe("15m"), Timeframe("2m")).validate()


def test_mtf_scalping_profile_matches_legacy_timeframes():
    from algotrade.strategies.mtf_adx.strategy import MtfAdxPullbackStrategy

    strat = MtfAdxPullbackStrategy("mtf", [], params={"profile": "scalping"})
    assert strat.role_minutes(15) == 15
    assert strat.role_minutes(5) == 5
    assert strat.role_minutes(2) == 2


def test_intraday_profile_replay_smoke():
    p = parse_params({"indicators": {"min_candles_2m": 20, "min_candles_5m": 20, "min_candles_15m": 20}})
    data = _replay_data(days=8, seed=19)
    res = run_replay(data, p, variants=[], oos_fraction=0, profile="intraday")
    assert res.days
