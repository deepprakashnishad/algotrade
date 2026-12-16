"""Intraday safety: square-off confirmation, loss limits, persistence, restarts."""

import pytest

from algotrade.alerts import Level
from algotrade.execution.engine import PosState
from algotrade.models import Direction
from algotrade.risk.squareoff import Phase
from algotrade.strategy.stops import FixedStop

from .conftest import INFY, RELIANCE, Harness, ist, make_cfg

B = Direction.BULLISH


def enter(h, inst=RELIANCE, price=2500.0, stop=10):
    h.tick(inst, price)
    h.signal(inst.token, B, FixedStop(points=stop))
    h.tick(inst, price)
    return [p for p in h.engine.active() if p.traded == inst][-1]


def keep_ticking(h, seconds, prices):
    """Advance in 1s steps, ticking each instrument so data stays fresh."""
    for _ in range(int(seconds)):
        for inst, px in prices:
            h.tick(inst, px, advance=0)
        h.advance(1)


# ---------------------------------------------------------------- square-off

def test_scheduled_square_off_closes_and_confirms_at_broker(tmp_path):
    h = Harness(tmp_path, start=ist(15, 9, 50))
    h.risk.state.last_entry_ts = None
    h.cfg.session.last_entry = h.cfg.session.square_off  # allow a late entry for the test
    p = enter(h)
    assert p.state is PosState.OPEN
    keep_ticking(h, 15, [(RELIANCE, 2501)])
    assert p.state is PosState.CLOSED and p.exit_reason.startswith("SQUAREOFF")
    assert h.app.squareoff.phase is Phase.CONFIRMED
    assert all(bp.net_qty == 0 for bp in h.broker.positions())
    assert "Square-off confirmed: all MIS positions flat at broker" in h.alerts.titles(Level.INFO)
    # entries are blocked after square-off
    h.signal(RELIANCE.token, B, FixedStop(points=10))
    h.tick(RELIANCE, 2501)
    assert "square-off" in h.engine.rejections[-1][1] or "last entry" in h.engine.rejections[-1][1]


def test_square_off_not_assumed_when_exit_does_not_fill(tmp_path):
    h = Harness(tmp_path, start=ist(15, 9, 50))
    h.cfg.session.last_entry = h.cfg.session.square_off
    p = enter(h)
    h.broker.fills_enabled = False  # exchange/broker never fills our exits
    keep_ticking(h, 30, [(RELIANCE, 2501)])
    assert h.app.squareoff.phase is Phase.FLATTENING  # NOT confirmed
    assert p.state is PosState.EXITING
    assert not any("FAILED" in t for t in h.alerts.titles(Level.CRITICAL))
    keep_ticking(h, 110, [(RELIANCE, 2501)])  # beyond the 120s confirm timeout
    assert h.app.squareoff.phase is Phase.FAILED
    failed = [a for a in h.alerts.alerts if a.title.startswith("SQUARE-OFF FAILED")]
    assert failed and "RELIANCE +10" in failed[0].detail
    keep_ticking(h, 61, [(RELIANCE, 2501)])
    assert len([a for a in h.alerts.alerts if a.title.startswith("SQUARE-OFF FAILED")]) >= 2  # keeps alerting
    # broker recovers: exits fill, square-off becomes confirmed
    h.broker.fills_enabled = True
    keep_ticking(h, 10, [(RELIANCE, 2501)])
    assert p.state is PosState.CLOSED
    assert h.app.squareoff.phase is Phase.CONFIRMED


def test_square_off_not_confirmed_when_positions_api_fails(tmp_path):
    h = Harness(tmp_path, start=ist(15, 9, 50))
    h.cfg.session.last_entry = h.cfg.session.square_off
    enter(h)
    h.broker.fail_positions = True
    keep_ticking(h, 140, [(RELIANCE, 2501)])
    assert h.app.squareoff.phase is Phase.FAILED
    assert any("could not read positions" in a.detail for a in h.alerts.alerts if a.level is Level.CRITICAL)


def test_square_off_adopts_and_closes_untracked_broker_position(tmp_path):
    h = Harness(tmp_path, start=ist(15, 9, 55))
    h.tick(INFY, 1500)
    h.broker.set_position(INFY, -20, 1500.0)  # e.g. a manual short or a missed update
    keep_ticking(h, 15, [(INFY, 1499)])
    assert any("Adopted untracked position INFY" in t for t in h.alerts.titles())
    assert all(bp.net_qty == 0 for bp in h.broker.positions())
    assert h.app.squareoff.phase is Phase.CONFIRMED


def test_position_reappearing_after_confirmation_is_closed_again(tmp_path):
    h = Harness(tmp_path, start=ist(15, 10, 5))
    keep_ticking(h, 5, [(INFY, 1500)])
    assert h.app.squareoff.phase is Phase.CONFIRMED
    h.broker.set_position(INFY, 5, 1500.0)
    keep_ticking(h, 35, [(INFY, 1500)])
    assert "Position re-opened after square-off" in h.alerts.titles(Level.CRITICAL)
    assert all(bp.net_qty == 0 for bp in h.broker.positions())


def test_square_off_time_must_precede_broker_cutoff():
    from algotrade.config import ConfigError

    with pytest.raises(ConfigError, match="square_off"):
        make_cfg(session={"square_off": "15:24"})
    make_cfg(session={"square_off": "15:20"})


# ---------------------------------------------------------------- risk limits

def test_max_trades_per_day(h):
    for i in range(3):
        p = enter(h)
        h.tick(RELIANCE, 2480)  # gaps through the protective SL's limit price
        h.advance(4)  # after the trigger grace the SL is converted to a marketable limit
        assert p.state is PosState.CLOSED
        h.clock.advance(61)
    h.signal(RELIANCE.token, B, FixedStop(points=10))
    h.tick(RELIANCE, 2500)
    assert "max trades" in h.engine.rejections[-1][1]


def test_cooldown_between_trades(h):
    enter(h)
    h.tick(RELIANCE, 2480)
    h.signal(INFY.token, B, FixedStop(points=10))
    h.tick(INFY, 1500, advance=10)
    assert "cooldown" in h.engine.rejections[-1][1]
    h.clock.advance(60)
    h.signal(INFY.token, B, FixedStop(points=10))
    h.tick(INFY, 1500)
    assert h.engine.active()


def test_max_simultaneous_positions(tmp_path):
    h = Harness(tmp_path, make_cfg(risk={"max_open_positions": 1, "cooldown_seconds": 0}))
    enter(h)
    h.signal(INFY.token, B, FixedStop(points=10))
    h.tick(INFY, 1500)
    assert "simultaneous" in h.engine.rejections[-1][1]


def test_last_entry_time(tmp_path):
    h = Harness(tmp_path, start=ist(14, 45))
    h.signal(RELIANCE.token, B, FixedStop(points=10))
    h.tick(RELIANCE, 2500)
    assert "last entry" in h.engine.rejections[-1][1]


def test_daily_loss_limit_on_mtm_trips_kill_switch_and_flattens(tmp_path):
    h = Harness(tmp_path, make_cfg(risk={"max_daily_loss": 300}))
    h.tick(RELIANCE, 2500)
    h.signal(RELIANCE.token, B, FixedStop(points=100))
    h.tick(RELIANCE, 2500)
    [p] = h.engine.active()
    h.tick(RELIANCE, 2470)  # -300 gross + charges -> breach before the stop
    keep_ticking(h, 3, [(RELIANCE, 2470)])
    assert h.risk.state.kill
    assert p.state is PosState.CLOSED and "daily loss" in p.exit_reason
    assert "Kill switch: trading stopped for today" in h.alerts.titles(Level.CRITICAL)
    h.clock.advance(3600)
    h.signal(INFY.token, B, FixedStop(points=10))
    h.tick(INFY, 1500)
    assert "kill switch" in h.engine.rejections[-1][1]


# ---------------------------------------------------------------- persistence

def test_risk_state_survives_restart(tmp_path):
    db = tmp_path / "risk.sqlite"
    h = Harness(tmp_path, db=db)
    enter(h)
    h.tick(RELIANCE, 2480)
    trades, realized = h.risk.state.trades, h.risk.state.realized
    h.risk_store.flush()
    h.risk_store.close()

    h2 = Harness(tmp_path, db=db, start=ist(9, 31))  # same day, 1 min later
    assert h2.risk.state.trades == trades == 1
    assert h2.risk.state.realized == pytest.approx(realized)
    h2.signal(INFY.token, B, FixedStop(points=10))
    h2.tick(INFY, 1500)
    assert "cooldown" in h2.engine.rejections[-1][1]  # cooldown also survives
    h2.risk_store.close()


def test_kill_switch_survives_restart(tmp_path):
    db = tmp_path / "risk.sqlite"
    h = Harness(tmp_path, db=db)
    h.risk.trip("manual test")
    h.risk_store.close()
    h2 = Harness(tmp_path, db=db, start=ist(11, 0))
    h2.signal(INFY.token, B, FixedStop(points=10))
    h2.tick(INFY, 1500)
    assert "kill switch" in h2.engine.rejections[-1][1]
    h2.risk_store.close()


def test_restart_cannot_loosen_todays_limits(tmp_path):
    db = tmp_path / "risk.sqlite"
    h = Harness(tmp_path, db=db)
    h.risk_store.close()
    looser = make_cfg(risk={"max_trades_per_day": 50, "max_daily_loss": 99999, "cooldown_seconds": 0})
    h2 = Harness(tmp_path, looser, db=db)
    assert h2.risk.cfg.max_trades_per_day == 3
    assert h2.risk.cfg.max_daily_loss == 1000
    assert h2.risk.cfg.cooldown_seconds == 60
    h2.risk_store.close()


def test_new_day_resets_counters(tmp_path):
    from datetime import date

    db = tmp_path / "risk.sqlite"
    h = Harness(tmp_path, db=db)
    h.risk.trip("yesterday")
    h.risk_store.close()
    h2 = Harness(tmp_path, db=db, start=ist(9, 30, day=date(2026, 12, 17)))
    assert not h2.risk.state.kill and h2.risk.state.trades == 0
    h2.risk_store.close()


def test_startup_adopts_and_exits_leftover_position(tmp_path):
    h = Harness(tmp_path, start=ist(10, 0))
    h.tick(RELIANCE, 2500)
    h.broker.set_position(RELIANCE, 10, 2490.0)
    h.app.startup_checks()
    keep_ticking(h, 3, [(RELIANCE, 2500)])
    assert all(bp.net_qty == 0 for bp in h.broker.positions())
    assert any("Adopted untracked position RELIANCE" in t for t in h.alerts.titles())


def test_reconcile_detects_unknown_exposure(h):
    h.tick(INFY, 1500)
    h.broker.set_position(INFY, 7, 1500.0)
    keep_ticking(h, 31, [(INFY, 1500)])
    assert "Broker position mismatch: entries blocked" in h.alerts.titles(Level.CRITICAL)
    assert all(bp.net_qty == 0 for bp in h.broker.positions())


def test_realized_loss_limit_flattens_other_open_positions(tmp_path):
    h = Harness(tmp_path, make_cfg(risk={"max_daily_loss": 150, "cooldown_seconds": 0},
                                   execution={"reconcile_interval_s": 600}))
    a = enter(h, RELIANCE, 2500, stop=10)  # risk ~100 + charges
    b = enter(h, INFY, 1500, stop=50)
    h.tick(INFY, 1499)
    h.tick(RELIANCE, 2484)  # RELIANCE stops out at a loss beyond the limit
    assert a.state is PosState.CLOSED and h.risk.state.realized < -150
    assert h.risk.state.kill
    keep_ticking(h, 3, [(INFY, 1499), (RELIANCE, 2484)])
    assert b.state is PosState.CLOSED and "kill switch" in b.exit_reason
