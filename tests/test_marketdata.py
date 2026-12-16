from datetime import timedelta

from algotrade.clock import FakeClock
from algotrade.marketdata.candles import CandleBuilder, bucket_start, resample
from algotrade.marketdata.health import FeedHealth, FeedState
from algotrade.marketdata.store import MarketDataStore
from algotrade.models import Candle, Tick

from .conftest import RELIANCE, ist

from datetime import time

T = RELIANCE.token


def tk(when, px, vol=None, mono=0):
    return Tick(T, px, when, mono, vol)


def test_bucket_alignment_is_anchored_to_session_open():
    o, c = time(9, 15), time(15, 30)
    assert bucket_start(ist(9, 15, 0), 3, o, c) == ist(9, 15)
    assert bucket_start(ist(9, 17, 59), 3, o, c) == ist(9, 15)
    assert bucket_start(ist(9, 18, 0), 3, o, c) == ist(9, 18)
    assert bucket_start(ist(9, 44, 59), 30, o, c) == ist(9, 15)
    assert bucket_start(ist(15, 20), 30, o, c) == ist(15, 15)
    assert bucket_start(ist(9, 14, 59), 1, o, c) is None  # pre-open
    assert bucket_start(ist(15, 30), 1, o, c) is None


def test_forming_vs_completed_and_ohlcv():
    b = CandleBuilder(T, 1)
    assert b.on_tick(tk(ist(9, 15, 1), 100, vol=1000)).completed == []
    b.on_tick(tk(ist(9, 15, 20), 102, vol=1100))
    b.on_tick(tk(ist(9, 15, 40), 99, vol=1250))
    f = b.forming
    assert (f.open, f.high, f.low, f.close, f.volume, f.complete) == (100, 102, 99, 99, 250, False)
    res = b.on_tick(tk(ist(9, 16, 2), 101, vol=1300))
    [c] = res.completed
    assert c.complete and c.start == ist(9, 15) and c.close == 99
    assert b.forming.start == ist(9, 16) and b.forming.volume == 50


def test_candle_completes_by_time_without_new_tick():
    b = CandleBuilder(T, 5, close_grace_s=1)
    b.on_tick(tk(ist(9, 15, 5), 100))
    assert b.close_due(ist(9, 20, 0)).completed == []  # within grace
    [c] = b.close_due(ist(9, 20, 1)).completed
    assert c.complete and b.forming is None
    # a late tick for the closed bucket is ignored, not used to reopen it
    assert b.on_tick(tk(ist(9, 19, 59), 105)).completed == [] and b.late_ticks == 1
    assert b.forming is None


def test_missing_candles_are_reported():
    b = CandleBuilder(T, 1)
    b.on_tick(tk(ist(9, 15, 5), 100))
    res = b.on_tick(tk(ist(9, 19, 5), 101))
    assert len(res.completed) == 1
    [g] = res.gaps
    assert g.missing_starts == [ist(9, 16), ist(9, 17), ist(9, 18)]


def test_gap_against_preloaded_history():
    s = MarketDataStore()
    s.add_instrument(RELIANCE, [1])
    hist = [Candle(T, 1, ist(9, 15) + timedelta(minutes=i), 1, 1, 1, 1) for i in range(10)]  # 9:15..9:24
    n = s.preload(T, 1, hist, now=ist(9, 24, 30))  # the 9:24 candle is still forming -> dropped
    assert n == 9 and s.candles(T, 1)[-1].start == ist(9, 23)
    _, gaps = s.on_tick(tk(ist(9, 26, 1), 1))
    assert gaps and gaps[0].missing_starts == [ist(9, 24), ist(9, 25)]


def test_multi_timeframe_simultaneous():
    s = MarketDataStore()
    s.add_instrument(RELIANCE, [1, 2, 3, 5, 15, 30])
    px = 100.0
    t = ist(9, 15, 0)
    done = []
    while t < ist(10, 15):
        c, _ = s.on_tick(tk(t, px))
        done += c
        px += 0.05
        t += timedelta(seconds=10)
    counts = {tf: len(s.candles(T, tf)) for tf in (1, 2, 3, 5, 15, 30)}
    assert counts == {1: 59, 2: 29, 3: 19, 5: 11, 15: 3, 30: 1}
    assert s.forming(T, 30).start == ist(9, 45)
    assert s.candles(T, 5, n=2, include_forming=True)[-1].complete is False
    # same-period candles agree across timeframes
    c15 = s.candles(T, 15)[0]
    c5 = s.candles(T, 5)[:3]
    assert c15.open == c5[0].open and c15.close == c5[-1].close
    assert c15.high == max(c.high for c in c5)


def test_resample_one_minute_to_two_minute():
    ones = [Candle(T, 1, ist(9, 15) + timedelta(minutes=i), 10 + i, 11 + i, 9 + i, 10.5 + i, 100, True)
            for i in range(5)]
    twos = resample(ones, 2)
    assert [c.start for c in twos] == [ist(9, 15), ist(9, 17), ist(9, 19)]
    assert twos[0].open == 10 and twos[0].close == 11.5 and twos[0].high == 12 and twos[0].volume == 200
    assert twos[0].complete and twos[1].complete and not twos[2].complete


def test_stale_and_disconnect_detection():
    clock = FakeClock(ist(9, 30))
    h = FeedHealth(stale_after_s=5)
    h.watch(T)
    assert h.entries_allowed([T], clock.monotonic_ns())[0] is False  # not connected
    h.set_state(FeedState.CONNECTED, clock.monotonic_ns())
    assert "stale" in h.entries_allowed([T], clock.monotonic_ns())[1]  # never ticked
    h.on_tick(T, clock.monotonic_ns())
    assert h.entries_allowed([T], clock.monotonic_ns()) == (True, "")
    clock.advance(6)
    assert h.stale_tokens(clock.monotonic_ns()) == [T]
    h.set_state(FeedState.RECONNECTING, clock.monotonic_ns())
    assert h.disconnects == 1
    assert {i.kind for i in h.issues(clock.monotonic_ns())} == {"disconnected", "stale"}
