"""Traffic Light in the paper-trading app, in option mode, and in the dashboard.
Hand-made or synthetic prices only."""

from __future__ import annotations

import json
from datetime import date

import pytest

from algotrade import __main__
from algotrade.app import plan_strategies
from algotrade.config import ConfigError, load_config
from algotrade.dashboard import OfflineApp, build_dashboard
from algotrade.journal import StrategyDB
from algotrade.strategies.traffic_light import TrafficLightStrategy

from .conftest import NIFTY, RELIANCE, Harness, ist, make_cfg
from .strategy_fixtures import minute_candles, trading_days
from .test_strategy_replay import bars
from .test_traffic_light import GREEN, PAIR, RED, one, replay

UP_MOVE = (99, 103, 99, 103)


class Paper(Harness):
    """The real app, paper broker and event loop, fed with ticks."""

    def __init__(self, tmp_path, **params):
        super().__init__(tmp_path, make_cfg(), start=ist(9, 39, 50))
        self.app.journal = self.db = StrategyDB(tmp_path / "strategy.sqlite", "paper")
        self.inst = NIFTY if params.get("execution_mode") == "option_buying" else RELIANCE
        self.store.add_instrument(self.inst, (1, 5))
        self.tl = TrafficLightStrategy("tl", [self.inst.token], {"profile": "scalping", "timeframe": "1m", **params})
        self.app.add_strategy(self.tl, TrafficLightStrategy.journal_id)
        self.tl.on_start(self.app.strategies.context("tl"))
        self.minute = ist(9, 40)

    @property
    def stock(self):
        return self.tl.stocks[self.inst.token]

    def candle(self, *ohlc, inst=None):
        """Four ticks in the next minute: open, then the far side, the near side, close."""
        o, h, l, c = ohlc
        for s, px in zip((2, 15, 30, 55), (o, *((l, h) if c >= o else (h, l)), c)):
            at = self.minute.replace(second=s)
            self.tick(inst or self.inst, px, advance=(at - self.clock.now()).total_seconds())
        self.minute = self.minute.replace(minute=self.minute.minute + 1)

    def setups(self):
        self.db.flush()
        return [{**r, "details": json.loads(r["details"])} for r in
                self.db.query("SELECT * FROM setups ORDER BY setup_start, token")]


def test_paper_trading_makes_the_same_decision_as_the_replay(tmp_path):
    h = Paper(tmp_path)
    for c in (GREEN, RED, (99, 99, 99, 99), UP_MOVE, (103, 120, 103, 120)):
        h.candle(*c)
    h.advance(3)
    h.db.flush()
    (live,) = h.db.query("SELECT * FROM trades")
    t = one(replay(bars({**PAIR, "09:43": UP_MOVE, "09:44": (103, 120, 103, 120)})))
    for key in ("direction", "initial_stop", "exit_reason", "strategy_id", "strategy_version", "profile"):
        assert live[key] == t[key], key
    (s,) = h.setups()
    assert s["details"]["confirmed"] == t["details"]["signal"]["setup_facts"]["confirmed"]
    assert live["entry_price"] >= 103, "the first tick beyond 102.05 was 103: nobody sold at the level"
    risk = live["entry_price"] - 98
    assert s["outcome"] == "TARGET_HIT" and s["details"]["trade"]["target"] == pytest.approx(live["entry_price"] + 2 * risk)


def test_a_position_gets_a_protective_stop_and_is_not_reversed(tmp_path):
    h = Paper(tmp_path)
    for c in (GREEN, RED, UP_MOVE):
        h.candle(*c)
    h.advance(1)
    (pos,) = h.engine.active()
    assert pos.live_exit.protective and pos.live_exit.trigger == 98 and h.stock.state == "POSITION_OPEN"
    h.tick(RELIANCE, 97)
    h.advance(6)
    assert not h.engine.active() and len(h.engine.closed_trades) == 1
    shown = h.app.snapshot()["strategies"]["tl"]["watched"][0]["setup"]
    assert (shown["state"], shown["trades_today"], shown["locked"], shown["last"]["outcome"]) == (
        "DAILY_LOCKED", 1, "DAILY_TRADE_LIMIT", "STOP_LOSS_HIT")


def test_the_live_page_sees_a_waiting_setup(tmp_path):
    h = Paper(tmp_path)
    for c in (GREEN, RED, (99, 99, 99, 99)):
        h.candle(*c)
    snap = h.app.snapshot()["strategies"]["tl"]
    shown = snap["watched"][0]["setup"]
    assert snap["active_setups"] == 1 and shown["state"] == "WAITING_FOR_BREAKOUT"
    assert (shown["current"]["buy_above"], shown["current"]["sell_below"]) == (102.05, 97.95)


def test_a_restart_does_not_lift_the_daily_limit(tmp_path):
    h = Paper(tmp_path)
    for c in (GREEN, RED, UP_MOVE, (103, 103, 97, 97)):
        h.candle(*c)
    h.advance(6)
    h.db.flush()
    again = TrafficLightStrategy("tl", [RELIANCE.token], {"profile": "scalping", "timeframe": "1m"})
    again.configure_runtime({"run_mode": "paper", "journal": h.db})
    again.on_start(h.app.strategies.context("tl"))
    s = again.stocks[RELIANCE.token]
    assert (s.trades, s.losses_in_a_row, s.state) == (1, 1, "DAILY_LOCKED")


def test_missing_candles_cancel_the_waiting_setup(tmp_path):
    h = Paper(tmp_path)
    for c in (GREEN, RED, (99, 99, 99, 99)):
        h.candle(*c)
    assert h.stock.chart.setup
    h.tick(RELIANCE, 103, advance=200)  # nothing for three minutes, then a price beyond the range
    assert not h.engine.active() and h.setups()[0]["reasons"] == '["CANDLES_MISSING"]'


def test_account_limits_still_apply(tmp_path):
    h = Paper(tmp_path)
    h.risk.block("test")
    for c in (GREEN, RED, UP_MOVE):
        h.candle(*c)
    assert not h.engine.active() and "entries blocked" in h.setups()[0]["reasons"] and h.stock.trades == 0


# ------------------------------------------------------------------ option buying
def option_signal(tmp_path, down=False, **params):
    """The index makes a pair (24180 to 24215) and breaks it in the third minute."""
    h = Paper(tmp_path, execution_mode="option_buying", **params)
    h.candle(24210, 24215, 24190, 24212)
    h.candle(24212, 24214, 24180, 24185)
    h.candle(*((24185, 24185, 24170, 24170) if down else (24185, 24221, 24185, 24221)))
    return h


def test_a_signal_selects_the_contract_and_the_premium_decides(tmp_path):
    h = option_signal(tmp_path)
    ce = h.opt(24200, "CE")
    assert h.stock.premium.inst == ce and not h.engine.active(), "the break of the index alone buys nothing"
    h.candle(100, 104, 99, 103, inst=ce)
    h.candle(103, 103.5, 98, 99, inst=ce)
    h.tick(ce, 99, advance=8)  # the pair is complete: range 98 to 104
    assert h.stock.premium.setup and not h.engine.active()
    h.tick(ce, 104.5, advance=5)
    h.advance(1)
    (pos,) = h.engine.active()
    assert (pos.traded, pos.side.value, pos.open_qty, pos.tracker.stop) == (ce, "BUY", 75, 98)
    assert pos.tracker.target == pytest.approx(pos.entry_avg + 2 * (pos.entry_avg - 98))
    assert pos.live_exit.trigger == 98, "a stop at the broker, on the premium"
    h.tick(ce, 125, advance=5)
    h.advance(3)
    h.db.flush()
    (trade,) = h.db.query("SELECT * FROM trades")
    assert (trade["symbol"], trade["exit_reason"], trade["direction"]) == (ce.tradingsymbol, "TARGET", "BUY")
    index, premium = (s["details"] for s in h.setups())
    assert index["contract"] == ce.tradingsymbol and premium["parent"] == index["id"]
    assert h.stock.premium is None and h.stock.trades == 1 and h.tl.tokens == [NIFTY.token]


def test_the_first_premium_candle_is_not_used_because_its_start_was_not_seen(tmp_path):
    h = option_signal(tmp_path)
    ce = h.opt(24200, "CE")
    h.minute = ist(9, 42)  # still the minute in which the contract was chosen
    h.tick(ce, 100, advance=1)
    h.tick(ce, 103, advance=1)
    h.minute = ist(9, 43)
    h.candle(103, 103.5, 98, 99, inst=ce)
    h.tick(ce, 99, advance=8)
    assert h.stock.premium.setup is None


def test_a_break_down_buys_a_put_and_the_strike_can_be_moved(tmp_path):
    h = option_signal(tmp_path, down=True, option_strike_selection=1)
    assert h.stock.premium.inst == h.opt(24200, "PE"), "24150 is at the money, one strike in is 24200"


def test_a_premium_that_never_breaks_out_ends_the_signal(tmp_path):
    h = option_signal(tmp_path, option_sync_candles=2)
    for _ in range(4):
        h.candle(24221, 24222, 24220, 24221)
    assert h.stock.premium is None and not h.engine.active() and h.tl.tokens == [NIFTY.token]
    assert (h.setups()[0]["outcome"], h.setups()[0]["reasons"]) == ("ENTRY_REJECTED", '["NO_PREMIUM_BREAKOUT"]')


def test_a_contract_that_does_not_exist_rejects_the_entry(tmp_path):
    h = option_signal(tmp_path, option_strike_selection=-50)
    assert h.setups()[0]["outcome"] == "ENTRY_REJECTED" and "not listed" in h.setups()[0]["reasons"]
    assert h.stock.premium is None


# ------------------------------------------------------- command line, reports, dashboard
CONFIG = """
mode = "paper"
data_dir = "{data}"
[paper]
slippage_ticks = 1
[[strategies]]
name = "traffic_light"
class = "algotrade.strategies.traffic_light:TrafficLightStrategy"
symbols = ["NSE:ABC"]
[strategies.params]
profile = "intraday"
timeframes = ["1m", "5m", "15m"]
max_trades_per_day = 0
"""


@pytest.fixture
def dash(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(CONFIG.format(data=(tmp_path / "data").as_posix()), encoding="utf-8")
    config = load_config(cfg)
    d = build_dashboard(OfflineApp(config), config, str(cfg), trading=False, port=0)
    d.cfg_path = cfg
    yield d
    d.server.server_close()
    d.db.close()


def test_a_run_can_be_checked_trade_by_trade_in_the_dashboard(dash, tmp_path):
    folder = tmp_path / "csv"
    folder.mkdir()
    days = trading_days(date(2026, 12, 19), 4)
    rows = [f"{c.start.isoformat()},{c.open},{c.high},{c.low},{c.close},{c.volume}"
            for c in minute_candles(1, days, vol=0.6, seed=11) if c.start != ist(12, 0, day=days[-1])]
    (folder / "ABC.csv").write_text("date,open,high,low,close,volume\n" + "\n".join(rows))
    __main__.main(["replay", "--config", str(dash.cfg_path), "--csv-dir", str(folder), "--synthetic", "--timeframe", "5m"])
    (r,) = dash.replays()
    assert (r["status"], r["strategy_id"], r["timeframes"]) == (
        "completed", "traffic-light", {"PULLBACK": "5m", "EXECUTION": "5m"})
    quality = r["data_quality"]["ABC"]
    assert quality["expected_bars"] - quality["bars"] == 1 and list(quality["days_with_missing_bars"].values()) == [1]

    page = dash.setups({"run": r["id"], "limit": "200"})
    assert page["total"] >= r["trades"] > 5 and sum(c["n"] for c in page["counts"]) == page["total"]
    assert all(s["details"]["candles"] for s in page["items"])
    won = dash.setups({"run": r["id"], "outcome": "TARGET_HIT"})
    assert {s["outcome"] for s in won["items"]} == {"TARGET_HIT"} and 0 < won["total"] < page["total"]

    for row in dash.trade_page({"run": r["id"]})["items"]:
        t = dash.trade(row["trade_id"], {"run": r["id"]})
        d = t["setup"]["details"]
        assert d["trade"]["exit"] == t["exit_price"] and d["id"] == t["details"]["signal"]["setup"]
        starts = [c[0][:16] for c in d["candles"]]
        assert d["first_candle"][:16] in starts and starts == sorted(starts)
        _, _, high, low, _ = d["candles"][-1]
        assert low - 0.051 <= t["exit_price"] <= high + 0.051, "the candle of the exit is drawn completely"
    stats = dash.performance({"run": r["id"]})
    assert {g["group"] for g in stats["by_direction"]} == {"Long", "Short"}
    assert [g["group"] for g in stats["by_month"]] == ["2026-12"]


def test_the_dashboard_offers_the_three_candles(dash):
    (s,) = dash.config()["strategies"]
    assert [c["PULLBACK"] for c in s["choices"]["intraday"]] == ["1m", "5m", "15m"]
    assert s["single_timeframe"] and s["version"] == TrafficLightStrategy.version


def test_a_replay_only_strategy_can_be_replayed_but_never_trades(dash):
    entry = dash.app.cfg.strategies[0]
    assert [p.entry for p in plan_strategies(dash.app.cfg)] == [entry]
    entry["replay_only"] = True
    assert plan_strategies(dash.app.cfg) == []
    c = dash.config()
    assert c["strategies"][0]["replay_only"] and c["active_profiles"] == [] and c["watchlist"] == []
    args, meta = dash.jobs._parse({"strategy": "traffic_light", "timeframe": "1m", "from": "2026-12-01", "to": "2026-12-02"})
    assert "--strategy=traffic_light" in args and meta["strategy"] == "traffic_light"
    entry["replay_only"] = "yes"
    with pytest.raises(ConfigError, match="replay_only"):
        dash.app.cfg.validate()


def test_the_dashboard_survives_a_profile_the_strategy_cannot_use(dash):
    del dash.app.cfg.strategies[0]["params"]["timeframes"]
    choices = dash.config()["strategies"][0]["choices"]
    assert choices["long-term"] == [], "its setup candle would be a week"
    assert choices["intraday"] == [{"PULLBACK": "15m", "EXECUTION": "5m"}]
