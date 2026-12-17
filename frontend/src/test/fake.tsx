import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { vi } from "vitest";
import { App } from "../App";
import type { Config, LiveState, ReplayRun, Stock } from "../types";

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
  entries_blocked: "", square_off: "IDLE", square_off_at: new Date(Date.now() + 3_600_000).toISOString(), open_positions: [], alerts: [],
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
  strategies: [{ name: "mtf_adx", id: "MTF_ADX_PULLBACK", version: "1.1", profiles: ["swing"], single_timeframe: false, has_variants: true,
    choices: { swing: [timeframes], "long-term": [timeframes] } }],
  variants: [{ id: "V0", description: "Baseline", entry_mode: "LIVE_BREAK", exit_mode: "EXTEND_3R_5R", filters: [], shadow: false },
    { id: "V1", description: "Other", entry_mode: "LIVE_BREAK", exit_mode: "EXTEND_3R_5R", filters: ["A"], shadow: true }],
};

export const replay: ReplayRun = {
  id: "r1", status: "completed", created_at: "2026-12-16T18:00:00+05:30", data_label: "SYNTHETIC", results_available: true, summary_available: true,
  profile: "swing", timeframes, from: "2026-12-01", to: "2026-12-10", trades: 3,
};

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
    "/api/trades": { items: [], total: 0, limit: 50, offset: 0 },
    "/api/performance": { variant: "V0", metrics, curve: [], by_variant: [], by_strategy: [], by_symbol: [], by_exit_reason: [], by_time: [] },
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
