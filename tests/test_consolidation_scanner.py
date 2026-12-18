"""Consolidation Opportunity Scanner on hand-made daily candles.

Every story: 80 days of steady trend (warms up ATR, never a consolidation), one wide day that no
range can include, ``k`` flat days between 995 and 1005, then what the test is about. ATR is about 12.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from algotrade.clock import IST
from algotrade.scanners import consolidation as c
from algotrade.scanners.kinds import KINDS, Market, Stock

KIND = KINDS["consolidation"]
START = date(2026, 1, 1)


def candles(o, h, l, cl, v=1000, n=25):
    """A day as 15-minute candles: the first has the whole range and volume, the rest sit at the close."""
    return {0: (o, h, l, cl, v), **{q: (cl, cl, cl, cl, 0) for q in range(1, n)}}


def story(*events, k=8, trend=80):
    """Daily (open, high, low, close) bars."""
    bars = [(700 + 3 * i, 705 + 3 * i, 695 + 3 * i, 700 + 3 * i) for i in range(trend)]
    bars.append((1000, 1030, 970, 1000))                                   # the wall
    bars += [(1000, 1005, 995, 999 if i % 2 else 1001) for i in range(k)]  # the range: support 995, resistance 1005
    return bars + list(events)


def stock(bars, price=None, after_close=False, index=None, extra=None, now=None, volumes=None):
    """``price``: today's last price so far (today unfinished). ``after_close``: the last bar is today."""
    dates = [(START + timedelta(days=i)).isoformat() for i in range(len(bars) + 1)]
    days = {d: candles(*b, v=(volumes or {}).get(i, 1000)) for i, (d, b) in enumerate(zip(dates, bars))}
    if after_close:
        today = dates[len(bars) - 1]
        upto = 25
    else:
        today = dates[len(bars)]
        days[today] = {q: (price, price, price, price, 10) for q in range(8)}
        upto = 8
    days |= extra or {}
    market = now and Market(datetime.fromisoformat(f"{today}T{now}").replace(tzinfo=IST))
    return Stock("X", days, index or {}, today, upto, market=market)


def run(s, **params):
    p = KIND.clean(params)
    return KIND.measure(s, p)


def codes(r):
    return [x["code"] for x in r["reasons"]]


BREAKOUT = (1000, 1012, 999, 1010)
BREAKDOWN = (1000, 1001, 988, 990)


# ------------------------------------------------------------ consolidations
def test_eight_sessions_make_a_consolidation_and_a_breakout_of_it_passes():
    r = run(stock(story(BREAKOUT), price=1008))
    assert r["passed"], r["reasons"]
    assert (r["signal"], r["status"], r["direction"]) == ("breakout", "Breakout confirmed", "Bullish")
    assert (r["consolidation_sessions"], r["support"], r["resistance"], r["level"]) == (8, 995, 1005, 1005)
    assert r["signal_age"] == 1 and r["confirmation_date"] == r["event_date"]
    assert r["distance_atr"] == pytest.approx(3 / r["atr"]) and r["proximity"] == "Very near"
    assert r["width_atr"] == pytest.approx(10 / r["atr"]) and r["efficiency"] < 0.35
    assert r["close_penetration_atr"] == pytest.approx(5 / r["atr"]) and r["penetration_atr"] is None
    assert r["price_source"] == "last completed 15-minute candle" and r["price_time"].endswith("11:15:00+05:30")


def test_seven_sessions_are_too_few():
    r = run(stock(story(BREAKOUT, k=7), price=1008))
    assert not r["passed"] and r["signal"] is None and r["consolidation_sessions"] is None


def test_a_slow_trend_is_narrow_enough_but_not_sideways():
    drift = [(1000 + 1.2 * i, 1005 + 1.2 * i, 995 + 1.2 * i, 1000 + 1.2 * i) for i in range(12)]
    bars = story(k=0)[:-0 or None] + drift + [(1015, 1030, 1014, 1028)]
    assert not run(stock(bars, price=1029))["passed"]
    r = run(stock(bars, price=1029), max_efficiency=None)
    assert r["signal"] == "breakout" and r["efficiency"] > 0.9  # what width alone would let through


def test_the_longest_window_is_chosen_and_only_one_signal_per_event():
    s = stock(story(BREAKOUT, k=20), price=1008)
    r = run(s)
    assert r["consolidation_sessions"] == 20
    events, _ = c.scan(c.history(s, False), KIND.clean({}))
    assert [e.signal for e in events if e.signal] == ["breakout"]


# -------------------------------------------------------------------- signals
def test_breakdown():
    r = run(stock(story(BREAKDOWN), price=993))
    assert r["passed"] and (r["signal"], r["direction"], r["level"]) == ("breakdown", "Bearish", 995)
    assert r["distance_atr"] == pytest.approx(2 / r["atr"])


def test_a_close_only_just_beyond_the_level_is_a_breach_not_a_breakout():
    r = run(stock(story((1000, 1006, 999, 1005.2)), price=1005.5))
    assert not r["passed"] and r["signal"] is None and "Boundary breached" in r["text"]


def test_single_candle_bullish_sweep():
    r = run(stock(story((1000, 1001, 990, 998)), price=997))
    assert r["passed"] and r["signal"] == "bullish_sweep" and r["status"] == "Failed breakdown confirmed"
    assert r["sweep_extreme"] == 990 and r["penetration_atr"] == pytest.approx(5 / r["atr"]) and r["close_penetration_atr"] is None
    assert r["reclaim_date"] == r["confirmation_date"] == r["event_date"] and r["level"] == 995


def test_single_candle_bearish_sweep():
    r = run(stock(story((1000, 1010, 999, 1002)), price=1003))
    assert r["passed"] and r["signal"] == "bearish_sweep" and r["sweep_extreme"] == 1010
    assert r["distance_atr"] == pytest.approx(2 / r["atr"])


def test_a_shallow_wick_is_not_a_sweep():
    assert run(stock(story((1000, 1006, 999, 1002)), price=1003))["signal"] is None  # 1 point, under 0.10 ATR


def test_multi_candle_sweep_counts_from_the_close_back_inside():
    bars = story((1000, 1001, 993, 994.8), (995, 999, 991, 998))  # below support for a day, back the next
    r = run(stock(bars, price=997))
    assert r["passed"] and r["signal"] == "bullish_sweep" and r["sweep_extreme"] == 991
    assert r["signal_age"] == 1 and r["event_date"] < r["reclaim_date"] == r["confirmation_date"]
    s = stock(bars, price=997)
    events, _ = c.scan(c.history(s, False), KIND.clean({}))
    assert len([e for e in events if e.signal]) == 1  # the second candle is not an event of its own


def test_a_breakout_that_falls_back_inside_in_time_becomes_a_failed_breakout():
    r = run(stock(story(BREAKOUT, (1009, 1011, 1001, 1003)), price=1002))
    assert r["passed"] and r["signal"] == "bearish_sweep" and r["status"] == "Failed breakout confirmed"
    assert r["sweep_extreme"] == 1012 and r["event_date"] < r["confirmation_date"]


def test_too_late_back_inside_invalidates_the_breakout():
    r = run(stock(story(BREAKOUT, (1009, 1011, 1004, 1003)), price=1002), reclaim_sessions=0)
    assert not r["passed"] and "INVALIDATED" in codes(r) and r["status"] == "Invalidated"


def test_a_sweep_is_invalidated_by_a_close_outside_the_range():
    r = run(stock(story((1000, 1001, 990, 998), (998, 999, 990, 993)), price=994))
    assert not r["passed"] and r["signal"] == "bullish_sweep" and "INVALIDATED" in codes(r)


# ------------------------------------------------------------ age and distance
def test_old_signals_expire_and_their_follow_through_is_not_a_new_breakout():
    bars = story(BREAKOUT, (1010, 1013, 1008, 1011), (1011, 1014, 1009, 1012))
    r = run(stock(bars, price=1006))  # back near the level, but the breakout is three sessions old
    assert not r["passed"] and "EXPIRED" in codes(r) and r["status"] == "Expired" and r["signal_age"] == 3


def test_today_is_age_zero_after_the_close():
    r = run(stock(story(BREAKOUT), after_close=True))
    assert r["signal_age"] == 0 and r["passed"] and r["price"] == 1010


def test_extended_prices_are_rejected():
    r = run(stock(story(BREAKOUT), price=1015))
    assert not r["passed"] and "EXTENDED" in codes(r) and r["proximity"] == "Moderately extended"
    assert run(stock(story(BREAKOUT), price=1015), max_distance_atr=1)["passed"]


def test_a_price_back_through_the_level_or_out_of_the_range_is_rejected():
    assert "BACK_THROUGH_LEVEL" in codes(run(stock(story(BREAKOUT), price=1003)))
    assert "OUTSIDE_RANGE" in codes(run(stock(story((1000, 1001, 990, 998)), price=994)))


@pytest.mark.parametrize("distance, want", [(0, "Very near"), (0.25, "Very near"), (0.26, "Near"), (0.5, "Near"),
                                            (0.51, "Moderately extended"), (1, "Moderately extended"), (1.01, "Highly extended")])
def test_proximity_bands(distance, want):
    assert c.proximity(distance) == want


def test_switched_off_types_and_both_boundaries():
    assert "TYPE_OFF" in codes(run(stock(story(BREAKOUT), price=1008), breakout=False))
    r = run(stock(story((1000, 1010, 990, 1000)), price=1000))  # beyond both in one session
    assert r["signal"] is None and not r["passed"]
    with pytest.raises(ValueError):
        KIND.clean({t: False for t in c.TYPES})


# --------------------------------------------------------------------- volume
def test_dominance_score_classes_and_zero_range_candles():
    rows = [(0, 10, 0, 10, 100), (0, 10, 0, 0, 300), (5, 5, 5, 5, 600)]  # +1, -1, neutral
    assert c.pressure(rows) == pytest.approx(-20)
    assert c.pressure([(5, 5, 5, 5, 100)]) == 0 and c.pressure([(0, 1, 0, 1, 0)]) is None
    bands = {25.01: "Strong bullish", 25: "Moderate bullish", 10.01: "Moderate bullish", 10: "Neutral", -10: "Neutral",
             -10.01: "Moderate bearish", -25: "Moderate bearish", -25.01: "Strong bearish"}
    assert {x: c.dominance_class(x) for x in bands} == bands
    assert [c.alignment(1, 30), c.alignment(1, -30), c.alignment(-1, -30), c.alignment(1, 5)] == ["Aligned", "Conflicting", "Aligned", "Neutral"]


def test_zones_by_typical_price():
    assert [c.zone_of((0, x, x, x, 1), 0, 30) for x in (5, 9.99, 10, 19.99, 20, 30)] == ["lower", "lower", "middle", "middle", "upper", "upper"]


def test_volume_of_the_range_only_from_15_minute_candles():
    # range days alternate closes 1001 (pressure +0.2) and 999 (-0.2); give the up days 3x the volume
    k = 8
    first = 81
    volumes = {first + i: 3000 if i % 2 == 0 else 1000 for i in range(k)} | {first + k: 50_000}  # the breakout's volume is left out
    r = run(stock(story(BREAKOUT), price=1008, volumes=volumes))
    assert r["volume_timeframe"] == "15m" and r["dominance_score"] == pytest.approx(10)
    assert r["bullish_pressure_pct"] == pytest.approx(55) and r["bearish_pressure_pct"] == pytest.approx(45)
    assert r["alignment"] == "Neutral" and r["dominance_class"] == "Neutral"
    assert r["confirmation_volume_ratio"] > 1.5
    zones = r["zones"]
    assert sum(z["volume_pct"] for z in zones.values()) == pytest.approx(100) and r["absorption"] is None


def test_missing_15_minute_candles_fall_back_to_daily_and_say_so():
    s = stock(story(BREAKOUT), price=1008)
    day = sorted(s.days)[85]
    del s.days[day][3]  # still a whole day (24 candles), but not every 15-minute candle
    r = run(s)
    assert r["volume_timeframe"] == "daily" and "1 of 8 days" in r["volume_data_quality"]


def test_dominance_filters_are_off_by_default():
    volumes = {81 + i: 1000 if i % 2 == 0 else 5000 for i in range(8)}  # bearish pressure under a breakout
    s = stock(story(BREAKOUT), price=1008, volumes=volumes)
    r = run(s)
    assert r["passed"] and r["alignment"] == "Conflicting"
    assert "ALIGNMENT" in codes(run(s, alignment="aligned"))
    with pytest.raises(ValueError):
        KIND.clean({"alignment": "aligned", "volume_dominance": False})


def test_optional_confirmations():
    s = stock(story(BREAKOUT), price=1008)
    assert "LOW_VOLUME" in codes(run(s, require_volume=True))  # the breakout had the usual volume
    assert "NO_NR7" in codes(run(s, require_nr7=True))         # every range day is as wide as the others


# ------------------------------------------------------------ timing and data
def test_nothing_after_the_run_is_seen():
    bars = story(BREAKOUT)
    early = stock(bars, price=1008)
    later = {(START + timedelta(days=len(bars) + i)).isoformat(): candles(1008, 1020, 1000, 1001) for i in range(1, 4)}
    late = stock(bars, price=1008, extra=later)
    assert run(early) == run(late)


def test_todays_unfinished_candle_only_if_provisional():
    s = stock(story(), price=1010, now="11:15")
    s.days[s.date] = {q: (1000, 1012, 999, 1010, 100) for q in range(8)}
    assert run(s)["signal"] is None
    s = stock(story(), price=1010, now="11:15")
    s.days[s.date] = {q: (1000, 1012, 999, 1010, 100) for q in range(8)}
    r = run(s, provisional=True)
    assert r["signal"] == "breakout" and r["provisional"] and r["signal_age"] == 0 and "(provisional)" in r["text"]


def test_a_missing_day_in_the_calendar_is_not_bridged():
    bars = story(BREAKOUT)
    dates = [(START + timedelta(days=i)).isoformat() for i in range(len(bars) + 1)]
    index = {d: candles(1, 1, 1, 1) for d in dates}
    index[(START - timedelta(days=1)).isoformat()] = candles(1, 1, 1, 1)
    s = stock(bars, price=1008, index=index)
    assert run(s)["passed"]
    gap = dates[85]
    s = stock(bars, price=1008, index=index)
    del s.days[gap]
    s.memo.clear()
    r = run(s)
    assert not r["passed"]


def test_order_nearest_then_newest_then_name():
    recs = {n: {"distance_atr": d, "signal_age": a, "consolidation_sessions": 8, "confirmation_volume_ratio": 1,
                "dominance_score": 0, "direction_sign": 1} for n, d, a in (("B", 0.1, 1), ("A", 0.1, 1), ("C", 0.1, 0), ("D", 0.05, 1))}
    assert c._order(recs, KIND.clean({})) == ["D", "C", "A", "B"]


def test_two_sessions_old_is_already_too_old():
    r = run(stock(story(BREAKOUT, (1010, 1012, 1008, 1009)), price=1008))
    assert r["signal_age"] == 2 and "EXPIRED" in codes(r)
    assert run(stock(story(BREAKOUT, (1010, 1012, 1008, 1009)), price=1008), fresh_sessions=3)["passed"]


def test_a_sweep_that_also_reaches_the_other_boundary_is_left_out():
    r = run(stock(story((1000, 1010, 999, 1008), (1008, 1009, 990, 1000)), price=1000))  # above, then below and back
    assert r["signal"] is None and not r["passed"]


def test_a_day_counts_only_after_1530_even_with_24_candles():
    bars = story()
    s = stock(bars, price=1010, now="15:20")
    s.days[s.date] = {q: (1000, 1012, 999, 1010, 100) for q in range(24)}
    s.upto = 24
    assert run(s)["signal"] is None
    s.memo.clear()
    s.market = Market(datetime.fromisoformat(f"{s.date}T15:30").replace(tzinfo=IST))
    assert run(s)["signal"] == "breakout"


# ------------------------------------------------- real market data (Kite, 15-minute candles made daily)
# The last 100 completed sessions, open high low close, verified by hand in December 2026.
# INFY, 2026-07-24 to 2026-12-17
INFY = """
1005 1020 991.2 1015.7  1041.2 1057.8 1033.7 1054.2  1072.4 1093.5 1072.4 1080.3  1121.3 1138.4 1103.1 1128.2  1141.8 1161.1 1125.5 1130.8
1093.8 1113.8 1082.4 1104.6  1119.5 1150.2 1112.6 1144.9  1141.8 1149.4 1127.5 1132.2  1148.4 1151.1 1136.3 1142.9  1147.8 1159.2 1137 1139.4
1134 1156.5 1129.7 1150.3  1151.7 1168.2 1148.9 1155.2  1161.4 1166.8 1155.5 1161.1  1159 1163.7 1137.2 1143.8  1143.8 1147.8 1131.1 1142.6
1144.2 1147.8 1132.9 1143  1137.8 1140.4 1104.4 1110.7  1099.3 1106.6 1087.6 1089.2  1100.4 1109.3 1088.9 1094.8  1117.4 1119.1 1100.5 1104.1
1107.6 1108.1 1093 1093.7  1101.3 1118.9 1096.9 1104.2  1106.6 1109.2 1094.8 1106.3  1116.4 1116.4 1093.3 1097.8  1094.9 1105.4 1082.4 1086.5
1098.4 1119.4 1098.1 1117.4  1113.1 1118.3 1086.2 1098.3  1102.7 1128.4 1100.4 1121.9  1112.2 1122.1 1093.6 1109.1  1118.4 1118.4 1097.4 1107.1
1107.6 1121 1100.2 1103.2  1084.7 1085 1060.7 1063  1070.5 1070.5 1054.7 1057.3  1035.3 1035.3 1003.5 1009.7  1016.3 1023.2 1004.3 1009
1008.9 1023.8 1006.6 1014.8  1060.7 1073.1 1047.7 1052.1  1058.3 1060.8 1029.9 1033.9  1031.3 1039.8 1025.1 1034.9  1038.1 1038.1 1014.8 1016.5
1018.2 1021.1 1007.2 1017.2  1014.5 1017.7 996.4 1004.3  998.9 1006.3 992.4 994.9  992.3 999.9 982.7 989.8  977.1 981.7 969.4 976.4
979.6 986.9 964.5 982.3  980.1 982.3 958.4 965.8  981.5 1001.1 970 973  987.4 1006.4 976.8 1005.9  1026.5 1028.7 987.4 996.2
995.2 997.6 980.7 986.4  983.5 986.4 967.9 969.7  979.6 990 970.7 974.7  984.7 1007.8 984.7 1002.9  1006.2 1010.6 988 992.7
1006.2 1041.2 1004 1037.4  1049.7 1071.8 1045.5 1065.8  1074.4 1101.5 1071.3 1081.3  1102.3 1141.7 1096.9 1137.2  1131 1131 1099.9 1102.6
1129 1144.7 1122.2 1138.9  1140.9 1148.2 1118.4 1128  1160.4 1171 1014.8 1128.2  1090 1135.2 1082.2 1135  1126.2 1139.7 1104 1126.1
1104.7 1108.4 1078.7 1091.3  1104.7 1119.1 1100 1117.4  1123.4 1157.5 1122.2 1149.9  1165.2 1167.8 1125.2 1131.1  1155.7 1162 1133.5 1140
1140.1 1145.9 1113.1 1123.9  1150 1172.5 1144.4 1164.8  1182.8 1198.8 1163 1174  1167.9 1168 1139 1150.9  1160 1170.6 1143.9 1147.7
1145 1154.8 1134.8 1149.4  1147.5 1155 1135.5 1138.5  1150 1159.9 1138.2 1141.9  1141 1145 1125.3 1130  1120 1127.8 1106.6 1108.9
1096.3 1097 1072.6 1091.9  1087 1118.8 1081.7 1093  1114.1 1132.4 1100 1107.4  1141.8 1151.9 1122.4 1128.5  1151 1185 1148.3 1181.2
1179 1179 1151.5 1154.2  1161 1194.7 1153.5 1189.6  1166.9 1185 1157.4 1183.1  1167 1170.8 1144.5 1155.3  1164 1173 1146.8 1153
1160 1180.9 1158.1 1169.9  1183 1223 1182.1 1220  1218 1261.5 1200.4 1236  1238 1258.6 1226.3 1254.5  1238.9 1238.9 1222.2 1229.9
1215 1220 1201.8 1208  1195.8 1205.7 1179.4 1185.3  1184.5 1187 1164.2 1168.9  1155.5 1155.5 1117.1 1123  1105 1117.5 1093.4 1099.8
"""
# TCS, 2026-07-06 to 2026-11-27
TCS = """
2090 2093 2050.6 2059  2050 2122.7 2049 2095.9  2094 2109.7 2048.8 2059.6  2057.5 2065 2016 2059  2105.2 2133.3 2064.6 2067.9
2075 2204.9 2065.1 2182.9  2182.9 2228 2179 2197  2174.1 2202.9 2145.4 2187  2206 2231.4 2187.8 2199.1  2224.8 2275 2215.1 2265
2280.1 2283.4 2245.1 2251  2245.1 2259.9 2218.5 2219  2216 2226.8 2201 2207  2204 2250 2193.6 2243.9  2205.1 2264.3 2205.1 2252
2286 2315 2272.4 2296  2325 2417.4 2323 2398  2440 2475.5 2415.1 2440  2440 2495 2423 2434  2385 2391 2326.1 2366.6
2383.9 2464.9 2383 2453.4  2463.1 2467.4 2435.1 2443  2460 2460.9 2408 2419.5  2417 2434.5 2368.5 2375  2375 2457.7 2375 2455
2452.7 2472.9 2423.5 2431.4  2438 2456.6 2428 2442.1  2445.7 2445.8 2300.1 2340.4  2349.7 2374.9 2332.3 2367  2375.1 2390 2333.4 2356
2351 2361.1 2310.6 2314.1  2300 2307 2281.1 2282.3  2293.6 2308.2 2258.3 2287  2319.4 2329 2288.1 2290  2290.1 2307.2 2263.3 2295
2302.4 2321.6 2279.5 2281  2305 2313.5 2262 2288.5  2305.1 2306.3 2266.4 2271.9  2270 2283.6 2243.9 2253.6  2272 2348.5 2263.3 2342
2342 2344.6 2306.2 2323  2355 2372 2325 2355.7  2347.9 2363 2303.5 2340  2353.6 2353.6 2316.1 2333.9  2330 2363.9 2302.4 2309.2
2290.1 2299.9 2260.1 2274.1  2270 2274.5 2244 2262  2237 2237 2193.2 2211  2199 2232 2190.6 2199.4  2185.5 2232.6 2185.5 2207.9
2275.5 2323 2260.1 2263.8  2270 2273.9 2172 2181.9  2171 2263.6 2162.5 2193.5  2177.2 2177.3 2101.2 2104.9  2090 2145 2075.3 2133.2
2135.1 2135.2 2098.2 2104  2099 2104.2 2077.6 2082  2076 2096.9 2067.1 2073.6  2054 2090.2 2038.1 2081  2100 2100 2051 2073.9
2065 2085.1 2036.3 2046.1  2069 2101 2051.3 2058  2052.6 2093.9 2045.1 2075.9  2114 2140.9 2063.6 2105  2097 2115 2082.7 2094
2085.2 2105 2076 2085.5  2104 2141.5 2060 2077  2086 2204 2086 2171.5  2184.9 2195.1 2120.9 2125  2156.9 2265.8 2155 2262
2274 2335.8 2265.6 2299.6  2347.2 2386.7 2335 2355.2  2382 2484.7 2375.7 2467.4  2458 2497 2432.1 2461  2484 2533.3 2476.5 2522
2520 2533 2479 2505.7  2568 2625 2517.2 2525.4  2500 2549.7 2491.6 2532.9  2514.1 2534.9 2465.4 2499.6  2449 2461.3 2408.2 2455
2490 2509.5 2464 2482.9  2495.2 2527.7 2494.2 2509.9  2523 2549.9 2492.9 2492.9  2520 2532 2480 2490.3  2481.4 2493.8 2420 2433.6
2479 2521.8 2475 2490  2533.6 2565 2489.6 2500  2489 2499.9 2449.6 2463.1  2500 2506 2442 2455  2442 2472 2422.5 2434
2438.6 2450.3 2400.2 2410  2435 2449.9 2388 2399  2395 2448 2384 2408  2382.5 2408 2382 2388  2367 2385.6 2327.7 2345.8
2325 2414.8 2317 2379.5  2420 2501.9 2401 2463.3  2510 2534 2487 2507.4  2523.6 2633.1 2523.6 2625  2629.9 2629.9 2563.1 2574
"""


def real(text):
    n = [float(x) for x in text.split()]
    return [tuple(n[i:i + 4]) for i in range(0, len(n), 4)]


@pytest.mark.parametrize("bars, signal, age, sessions, distance", [
    # INFY, 17 Dec 2026: a bullish sweep of support on 16 Dec, then on 17 Dec a close 0.48 ATR below the
    # 16-session range that holds the sweep's low. Was missed while the sweep kept its candles reserved.
    (INFY, "breakdown", 0, 16, 0.478),
    # TCS, 27 Nov 2026: on 25 Nov the close was only 0.02 ATR above the 10-session range, a breach and no
    # breakout; a shorter 8-session range with a lower high must not turn it into one. The breakout is
    # 26 Nov, out of the 21-session range that holds 25 Nov (age 1 on 27 Nov, 0.13 ATR away).
    (TCS, "breakout", 1, 21, 0.129),
])
def test_real_signals_after_a_sweep_and_after_a_breach_are_found(bars, signal, age, sessions, distance):
    r = run(stock(real(bars), after_close=True))
    assert r["passed"], r["reasons"]
    assert (r["signal"], r["signal_age"], r["consolidation_sessions"]) == (signal, age, sessions)
    assert r["distance_atr"] == pytest.approx(distance, abs=0.01)
