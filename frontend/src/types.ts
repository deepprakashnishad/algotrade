// Shapes returned by the API. See docs/api.md.

export interface Session {
  token: string;
  mode: "paper" | "live";
  trading: boolean;
  strategies: string[];
  replay_jobs_available: boolean;
}

export interface Metrics {
  trades: number;
  sample_warning: boolean;
  wins?: number;
  losses?: number;
  breakeven?: number;
  win_rate?: number;
  gross_pnl?: number;
  net_pnl?: number;
  charges?: number;
  total_net_r?: number;
  avg_win_r?: number | null;
  avg_loss_r?: number | null;
  realized_rr?: number | null;
  profit_factor?: number | null;
  expectancy_net_r?: number | null;
  expectancy_gross_r?: number | null;
  max_drawdown_r?: number;
  max_consecutive_losses?: number;
  ambiguous_trades?: number;
}

export interface Group extends Metrics {
  group: string;
}

export interface Alert {
  level: "INFO" | "WARNING" | "CRITICAL";
  title: string;
  detail: string;
  at: string | null;
}

export interface Progress {
  enabled: boolean;
  quantity: number;
  completed: number;
  trade_limit: number;
  status: string;
}

export interface Stock {
  token: number;
  symbol: string;
  ltp: number | null;
  ready: boolean;
  degraded: string;
  progress: Progress | null;
  phase: string;
  position: { qty: number; entry_price: number; stop: number; target: number | null; state: string } | null;
  trend_2m: { sma20: number; sma200: number; above: boolean; rising: boolean } | null;
  momentum_2m: { adx: number; adx_rising: boolean; pdi: number; mdi: number } | null;
  adx_5m: { adx: number; rising: boolean } | null;
  bias_15m: { adx: number | null; bullish: boolean } | null;
  setup: { candle: string; state: string; trigger: number; stop: number; distance: number | null } | null;
  failed: string[];
  conditions: Record<string, boolean>;
  filters: Record<string, boolean>;
}

/** A strategy uses some or all of these roles. Profiles always have all three. */
export type Timeframes = { TREND?: string; PULLBACK?: string; EXECUTION?: string };

export interface StrategyState {
  error?: string;
  profile: string;
  timeframes: Timeframes;
  monitored: number;
  active_setups: number;
  stocks: Stock[];
  shadow: Record<string, { description: string; open: number; setups: number }>;
}

export interface LiveState {
  trading: boolean;
  mode: "paper" | "live";
  time?: string;
  feed?: string;
  trades_today?: number;
  realized_net?: number;
  unrealized?: number;
  kill_switch?: string | null;
  entries_blocked?: string;
  square_off?: string;
  square_off_at?: string;
  open_positions?: [string, string, number, string][];
  strategies?: Record<string, StrategyState>;
  alerts?: Alert[];
  summary_real: Metrics;
  stock_metrics: Record<string, Metrics>;
}

export interface Trade {
  trade_id: string;
  strategy_id?: string | null;
  direction?: "BUY" | "SELL" | null;
  variant: string;
  mode: "REAL" | "SHADOW" | "REPLAY";
  run_mode: string;
  profile?: string | null;
  symbol: string;
  entry_ts: string | null;
  exit_ts: string | null;
  qty: number;
  entry_price: number;
  exit_price: number;
  initial_stop: number | null;
  final_stop: number | null;
  initial_risk: number | null;
  gross_pnl: number;
  charges: number;
  net_pnl: number;
  gross_r: number | null;
  net_r: number | null;
  mfe_r: number | null;
  mae_r: number | null;
  exit_reason: string;
  entry_mode: string;
  exit_mode: string;
  duration_s: number | null;
  entry_slippage: number | null;
  exit_slippage: number | null;
  ambiguous: number;
}

export interface TradeDetail extends Trade {
  details: Record<string, any>;
}

export interface TradePage {
  items: Trade[];
  total: number;
  limit: number;
  offset: number;
}

export interface CurvePoint {
  trade_id: string;
  exit_ts: string;
  symbol: string;
  net_r: number | null;
  total_r: number;
  drawdown_r: number;
}

export interface Performance {
  variant: string;
  metrics: Metrics;
  curve: CurvePoint[];
  /** Empty when the trades come from several strategies. */
  by_variant: Group[];
  by_strategy: Group[];
  by_symbol: Group[];
  by_exit_reason: Group[];
  by_time: Group[];
}

export interface ReplayRun {
  id: string;
  status: "queued" | "running" | "completed" | "failed" | "cancelled" | "interrupted" | "unknown";
  created_at: string;
  data_label: "REAL" | "SYNTHETIC" | "CSV_UNVERIFIED" | "UNKNOWN";
  results_available: boolean;
  summary_available: boolean;
  strategy?: string;
  strategy_id?: string;
  /** MTF_ADX_PULLBACK: setup candles in entry hours; `signals` are those that passed all trend rules. */
  candles_checked?: number;
  signals?: number;
  /** Trades those signals became. `trades` also counts the shadow variants. */
  signal_trades?: number;
  not_traded?: Record<string, number>;
  profile?: string;
  timeframes?: Timeframes;
  from?: string | null;
  to?: string | null;
  csv_dir?: string | null;
  oos?: number;
  out_of_sample_from?: string | null;
  overnight?: boolean;
  entry_rules?: EntryRules;
  square_off?: string | null;
  virtual_slippage_ticks?: number;
  symbols?: string[];
  trades?: number;
  days?: number;
  error?: string;
  progress?: { phase: "download" | "replay"; done: number; total: number };
}

export type Sample = "ALL" | "IN_SAMPLE" | "OUT_OF_SAMPLE";

export interface ReplayDetail extends ReplayRun {
  by_variant: (Metrics & { variant: string; sample: Sample })[];
}

export interface EntryRules {
  first_entry: string;
  last_entry: string;
  setup_valid_candles: number;
  setup_low_invalidates: boolean;
}

export interface Profile {
  name: string;
  timeframes: Timeframes;
  overnight: boolean;
  live_enabled: boolean;
  entry_rules: EntryRules | null;
  changes: Settings;
  replay_problem: string | null;
}

export interface Variant {
  id: string;
  description: string;
  entry_mode: string;
  exit_mode: string;
  filters: string[];
  shadow: boolean;
}

export type Settings = Record<string, unknown>;

export interface StrategyInfo {
  name: string;
  /** What the journal calls it. */
  id: string;
  version: string;
  profiles: string[];
  single_timeframe: boolean;
  choices: Record<string, Timeframes[]>;
  has_variants: boolean;
}

export interface Config {
  mode: string;
  session: Settings & { square_off: string };
  risk: Settings;
  execution: Settings;
  paper: Settings;
  charges: Settings;
  strategy: Settings & { max_test_quantity: number; approve_increment: number; virtual_slippage_ticks: number };
  filters: Settings;
  indicators: Settings;
  watchlist: string[];
  active_profiles: string[];
  strategies: StrategyInfo[];
  profiles: Profile[];
  variants: Variant[];
}
