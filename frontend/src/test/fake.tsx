import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { vi } from "vitest";
import { App } from "../App";
import type { Config, LiquidityRecord, LiveState, Opportunity, OpportunityState, ReplayRun, ScannerKind, ScannersState, Setup, Stock, ConsolidationRecord } from "../types";

export const timeframes = { TREND: "1d", PULLBACK: "1h", EXECUTION: "15m" };

export const stock: Stock = {
  token: 7, symbol: "INFY", ltp: 1500, ready: true, degraded: "", phase: "SETUP", position: null,
  progress: { enabled: false, quantity: 1, completed: 2, trade_limit: 10, status: "TESTING" },
  trend_2m: { sma20: 1490, sma200: 1450, above: true, rising: true },
  momentum_2m: { adx: 25, adx_rising: true, pdi: 30, mdi: 12 }, adx_5m: { adx: 22, rising: false }, bias_15m: { adx: 30, bullish: true },
  setup: { candle: "10:15", state: "WAITING", trigger: 1505, stop: 1490, distance: -5 },
  failed: ["5m_adx_rising"], conditions: { "2m_sma20_rising": true, "5m_adx_rising": false }, filters: {},
};

export const now = () => new Date().toISOString();

export const live = (changes: Partial<LiveState> = {}): LiveState => ({
  trading: true, mode: "paper", time: now(), feed: "CONNECTED", trades_today: 0, realized_net: 0, unrealized: 0, kill_switch: null,
  entries_blocked: "", square_off: "IDLE", square_off_at: new Date(Date.now() + 3_600_000).toISOString(), positions: [], alerts: [],
  strategies: { S: { profile: "swing", timeframes, monitored: 1, active_setups: 1, stocks: [stock], shadow: {} } },
  summary_real: { trades: 0, sample_warning: true }, stock_metrics: {}, ...changes,
});

const rules = { first_entry: "09:30", last_entry: "14:45", setup_valid_candles: 1, setup_low_invalidates: true };

export const config: Config = {
  mode: "paper", session: { square_off: "15:10:00" }, risk: {}, execution: {}, paper: {}, charges: {}, filters: {}, indicators: {},
  strategy: { max_test_quantity: 2, approve_increment: 10, virtual_slippage_ticks: 1 }, watchlist: ["NSE:INFY"], active_profiles: ["swing"],
  profiles: [
    { name: "swing", timeframes, overnight: true, live_enabled: false, entry_rules: rules, changes: {}, replay_problem: null },
    { name: "long-term", timeframes, overnight: true, live_enabled: false, entry_rules: { ...rules, setup_valid_candles: 5, setup_low_invalidates: false }, changes: { adx_min_2m: 25 }, replay_problem: "profile long-term: Kite has no 7m history for EXECUTION" },
  ],
  strategies: [{ name: "mtf_adx", id: "MTF_ADX_PULLBACK", version: "1.1", symbols: ["NSE:INFY"], profiles: ["swing"], single_timeframe: false, has_variants: true,
    choices: { swing: [timeframes], "long-term": [timeframes] } }],
  variants: [{ id: "V0", description: "Baseline", entry_mode: "LIVE_BREAK", exit_mode: "EXTEND_3R_5R", filters: [], shadow: false },
    { id: "V1", description: "Other", entry_mode: "LIVE_BREAK", exit_mode: "EXTEND_3R_5R", filters: ["A"], shadow: true }],
};

export const replay: ReplayRun = {
  id: "r1", status: "completed", created_at: "2026-12-16T18:00:00+05:30", data_label: "SYNTHETIC", results_available: true, summary_available: true,
  profile: "swing", timeframes, from: "2026-12-01", to: "2026-12-10", trades: 3,
};

const at = (time: string) => `2026-12-16T${time}:00+05:30`;
export const setup: Setup = {
  variant: "traffic_light:intraday:1m", token: 7, symbol: "ABC", setup_start: at("09:42"), outcome: "STOP_LOSS_HIT", reasons: [],
  details: {
    id: "7-1m-202612160942", symbol: "ABC", timeframe: "1m", first_candle: at("09:40"), second_candle: at("09:41"), confirmed: at("09:42"),
    pair: "green-red", range_high: 102, range_low: 98, range: 4, buy_above: 102.05, sell_below: 97.95, direction: "BULLISH", contract: null,
    trade: { direction: "BUY", stop: 98, entry: 102.05, entry_at: at("09:43"), exit: 98, exit_at: at("09:44"), target: 110.15, gross_pnl: -4.05, net_pnl: -5 },
    events: [{ at: at("09:42"), event: "SETUP_DETECTED", reason: "" }, { at: at("09:44"), event: "STOP_LOSS_HIT", reason: "", price: 98 }],
    candles: [[at("09:39"), 100, 100, 100, 100], [at("09:40"), 100, 102, 99, 101], [at("09:41"), 101, 101.5, 98, 99],
      [at("09:42"), 99, 99, 99, 99], [at("09:43"), 99, 103, 99, 103], [at("09:44"), 103, 103, 97, 97]],
  },
};

const reading = (symbol: string, chance: number, changes: Partial<Opportunity> = {}): Opportunity => ({
  symbol, chance, usual: 0.005, expected: 0.006, big_from: 0.01, count: 1, narrow: false, moved: null, was_big: null,
  conditions: { "relative volume": true, "size of gap": false }, ...changes,
});
export const opportunity = (changes: Partial<OpportunityState> = {}): OpportunityState => ({
  status: "done", progress: null, error: null, available: null, times: ["09:45", "11:15", "13:15"], lists: { watchlist: ["INFY", "TCS"], studied: ["LT"] },
  result: { date: "2026-12-16", scanned_at: "2026-12-16T11:16:00+05:30", stocks: 3, failed: [], moments: [
    { at: "09:45", average_chance: 0.133, counted: ["relative volume", "size of gap"], skipped: [], readings: [reading("TCS", 0.191, { moved: 0.012, was_big: true })] },
    { at: "11:15", average_chance: 0.138, counted: ["relative volume", "size of gap"], skipped: ["NEWCO"], readings: [reading("INFY", 0.25, { count: 4, narrow: true }), reading("TCS", 0.117)] }] },
  ...changes,
});

const param = { min: null, max: null, whole: false, optional: false, choices: [] };
export const scanners = (changes: Partial<ScannersState> = {}): ScannersState => ({
  status: "idle", progress: null, error: null, result: null, lists: { watchlist: ["INFY"], studied: ["LT"] },
  kinds: [
    { id: "price", title: "Price", about: "The last price.", params: [{ ...param, name: "min", label: "Lowest price", default: 100, optional: true }, { ...param, name: "max", label: "Highest price", default: null, optional: true }] },
    { id: "top", title: "Keep the top", about: "Ranks.", params: [{ ...param, name: "count", label: "How many stocks", default: 20, whole: true }, { ...param, name: "by", label: "Ranked by", default: "turnover", choices: [["turnover", "Turnover"], ["gain", "Gain"]] }] },
  ],
  scanners: [
    { id: "a", name: "Not cheap", kind: "price", params: { min: 100, max: null }, rule: "Price at least ₹100", problem: null },
    { id: "b", name: "Busiest", kind: "top", params: { count: 20, by: "turnover" }, rule: "Top 20 by turnover", problem: null },
  ],
  pipelines: [{ id: "p", name: "Morning", universe: "own", symbols: ["LT", "TCS"], steps: ["b", "a"] }], ...changes,
});

const number = { ...param, optional: true };
export const liquidityKind: ScannerKind = { id: "liquidity", title: "Liquidity", about: "Keeps stocks that trade enough.", params: [
  { ...number, name: "min_avg_daily_traded_value_crore", label: "Lowest traded value (₹ crore a day)", default: 50 },
  { ...number, name: "max_bid_ask_spread_bps", label: "Widest bid-ask spread (bps)", default: null },
  { ...param, name: "fno_only", label: "Only F&O stocks", default: true, flag: true },
  { ...param, name: "rank_by", label: "Rank by", default: "avg_traded_value", choices: [["avg_traded_value", "Average traded value"], ["price", "Price"]] },
  { ...param, name: "rank_order", label: "Order", default: "descending", choices: [["descending", "Highest first"], ["ascending", "Lowest first"]] }] };
export const liquid = (symbol: string, changes: Partial<LiquidityRecord> = {}): LiquidityRecord => ({
  symbol, price: 200, avg_traded_value: 7e8, traded_value_source: "estimated", avg_volume: 3_500_000, fno: true, bid: null, ask: null, spread_bps: null,
  observations: 20, lookback_days: 20, passed: true, reasons: [], data: { price: "ok", history: "ok", fno: "ok", quote: "not_requested" }, value: 7e8, ...changes,
});

export const consolidated = (symbol: string, changes: Partial<ConsolidationRecord> = {}): ConsolidationRecord => ({
  symbol, timeframe: "1d", atr_timeframe: "1d", unit: "sessions", signal_state: "Confirmed", consolidation_candles: 8,
  consolidation_start_time: "2026-12-05T09:15:00+05:30", consolidation_end_time: "2026-12-16T15:30:00+05:30",
  confirmation_time: "2026-12-17T15:30:00+05:30", signal_age_candles: 0, price: 1012, price_time: "2026-12-17T15:30:00+05:30", price_source: "last 15-minute candle", signal_type: "Bullish Breakout", signal: "breakout",
  direction: "Bullish", status: "Breakout confirmed", provisional: false, confirmation_date: "2026-12-17", event_date: "2026-12-17", signal_age: 0,
  consolidation_start: "2026-12-05", consolidation_end: "2026-12-16", consolidation_sessions: 8, support: 995, resistance: 1005, width_pct: 1, width_atr: 0.5,
  efficiency: 0.1, atr: 20, level: 1005, distance_pct: 0.7, distance_atr: 0.35, proximity: "Near", dominance_score: 12.5, dominance_class: "Moderate bullish",
  bullish_pressure_pct: 56.25, bearish_pressure_pct: 43.75, zones: { upper: { volume_pct: 50, pressure: 20 }, middle: { volume_pct: 30, pressure: 0 }, lower: { volume_pct: 20, pressure: -5 } },
  support_rejections: 1, resistance_rejections: 2, alignment: "Aligned", confirmation_volume_ratio: 1.8, penetration_atr: null, close_penetration_atr: 0.4, sweep_extreme: null, reclaim_date: null,
  volume_timeframe: "15m", volume_data_quality: "complete", passed: true, reasons: [], value: 0.35, ...changes,
});

type Answer = unknown | ((body: unknown, init?: RequestInit) => unknown);
export class Refusal {
  constructor(readonly status: number, readonly error: string, readonly code = "BAD_REQUEST") {}
}

/** Answers by path. Anything not listed gets a sensible empty result. */
export function fakeServer(routes: Record<string, Answer> = {}) {
  const posts: { path: string; body: unknown; token: string }[] = [];
  const asked: string[] = [];
  const metrics = { trades: 0, sample_warning: true };
  const all: Record<string, Answer> = {
    "/api/session": { token: "t1", mode: "paper", trading: true, strategies: ["S"], replay_jobs_available: true },
    "/api/state": () => live(),
    "/api/config": config,
    "/api/replays": { items: [] },
    "/api/reports": { items: [] },
    "/api/opportunity": { status: "idle", progress: null, error: null, result: null, available: null, times: [], lists: { watchlist: [], studied: [] } },
    "/api/setups": { items: [], total: 0, limit: 25, offset: 0 },
    "/api/trades": { items: [], total: 0, limit: 50, offset: 0 },
    "/api/performance": { variant: "V0", metrics, curve: [], by_variant: [], by_strategy: [], by_symbol: [], by_exit_reason: [], by_time: [] },
    "/api/scanners": scanners({ scanners: [], pipelines: [] }),
    ...routes,
  };
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    asked.push(url);
    const path = url.split("?")[0];
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (init?.method === "POST") posts.push({ path, body, token: (init.headers as Record<string, string>)["X-AlgoTrade-Token"] });
    const route = path in all ? all[path] : new Refusal(404, "not found", "NOT_FOUND");
    const answer = typeof route === "function" ? route(body, init) : route;
    const refused = answer instanceof Refusal;
    return new Response(JSON.stringify(refused ? { error: answer.error, code: answer.code } : answer), { status: refused ? answer.status : 200 });
  }));
  return { posts, asked };
}

export function open(page: string) {
  location.hash = `#/${page}`;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><App /></QueryClientProvider>);
}
