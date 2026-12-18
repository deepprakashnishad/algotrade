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
export type Timeframes = { TREND?: string; PULLBACK?: string; EXECUTION?: string; FALLBACK?: string };

/** An open position of any strategy. `pnl` counts from the entry, after estimated charges. */
export interface Position {
  id: string;
  strategy: string;
  symbol: string;
  side: "BUY" | "SELL";
  qty: number;
  state: string;
  overnight: boolean;
  entry_price: number | null;
  ltp: number | null;
  pnl: number | null;
  stop: number | null;
  target: number | null;
  /** Set when stop and target are prices of another instrument. */
  stop_on: string | null;
  opened_at: string | null;
}

/** What every strategy without its own per-stock report shows. */
export interface Watched {
  token: number;
  symbol: string;
  ltp: number | null;
  in_position: boolean;
  /** Strategies that wait for a range to break, such as Traffic Light. */
  setup?: {
    state: string;
    trades_today: number;
    max_trades: number;
    losses_in_a_row: number;
    locked: string;
    timeframe: string;
    contract: string | null;
    current: Omit<SetupDetails, "trade" | "events" | "candles"> | null;
    last: { outcome: string; reason: string; at: string } | null;
  };
  candles: { [role in keyof Timeframes]?: { count: number; need: number; start: string | null; close: number | null } };
}

export interface StrategyState {
  error?: string;
  profile: string;
  timeframes: Timeframes;
  monitored: number;
  active_setups: number;
  stocks: Stock[];
  watched?: Watched[];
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
  positions?: Position[];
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
  entry_session?: string | null;
  exit_session?: string | null;
  duration_s: number | null;
  entry_slippage: number | null;
  exit_slippage: number | null;
  ambiguous: number;
}

export interface TradeDetail extends Trade {
  details: Record<string, any>;
  setup?: Setup | null;
}

export interface SetupDetails {
  id: string;
  symbol: string;
  timeframe: string;
  first_candle: string;
  second_candle: string;
  confirmed: string;
  pair: string;
  range_high: number;
  range_low: number;
  range: number;
  buy_above: number;
  sell_below: number | null;
  direction: string;
  contract: string | null;
  /** Empty without a trade. The exit and target are added when it closes. */
  trade: {
    direction?: "BUY" | "SELL"; stop?: number; entry?: number; entry_at?: string; exit?: number; exit_at?: string;
    target?: number; gross_pnl?: number; net_pnl?: number;
  };
  events: { at: string; event: string; reason: string; price?: number }[];
  /** start, open, high, low, close */
  candles: [string, number, number, number, number][];
}

export interface Setup {
  variant: string;
  token: number;
  symbol: string;
  setup_start: string;
  outcome: string;
  reasons: string[];
  details: SetupDetails;
}

export interface SetupPage {
  items: Setup[];
  total: number;
  limit: number;
  offset: number;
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
  by_session?: Group[];
  by_month?: Group[];
  by_direction?: Group[];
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
  /** How many of `candles_checked` passed each trend rule. */
  rule_passes?: Record<string, number>;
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
  /** Signals on an index were followed as points: nothing that can be bought, and no charges. */
  index_points?: boolean;
  /** Market sessions the config allowed entries in; null: all. */
  allowed_sessions?: string[] | null;
  data_quality?: Record<string, { bars: number; expected_bars: number; days: number; days_with_missing_bars: Record<string, number> }>;
  symbols?: string[];
  trades?: number;
  days?: number;
  error?: string;
  progress?: { phase: "download" | "replay"; done: number; total: number };
}

export type Sample = "ALL" | "IN_SAMPLE" | "OUT_OF_SAMPLE";

export interface SessionStats extends Metrics {
  sample: Sample;
  session: string;
  signals: number | null;
  rejected: number | null;
  session_blocked: number | null;
  avg_win_rs?: number | null;
  avg_loss_rs?: number | null;
  avg_duration_s?: number | null;
  avg_mfe_r?: number | null;
  avg_mae_r?: number | null;
  avg_trades_per_day: number | null;
  net_per_hour: number | null;
}

export interface SessionComparison {
  sessions: { name: string; start: string; end: string; hours: number }[];
  target_rr: string | null;
  independent: SessionStats[];
  attribution: SessionStats[];
  findings: { session: string; notes: string[] }[];
  conclusion: string;
}

export interface ReplayDetail extends ReplayRun {
  session_comparison?: SessionComparison | null;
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
  symbols: string[];
  profiles: string[];
  single_timeframe: boolean;
  choices: Record<string, Timeframes[]>;
  has_variants: boolean;
  /** Never trades, not even on paper. */
  replay_only?: boolean;
  /** Profile -> market sessions it may enter in; null: all. */
  allowed_sessions?: Record<string, string[] | null>;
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
  market_sessions?: { enabled: boolean; sessions: { name: string; start: string; end: string }[] };
  profiles: Profile[];
  variants: Variant[];
}

/** One stock at one decision time. Moves are fractions of the price, up or down: there is no direction. */
export interface Opportunity {
  symbol: string;
  chance: number;
  usual: number;
  expected: number;
  big_from: number;
  conditions: Record<string, boolean>;
  count: number;
  narrow: boolean;
  /** What followed until 15:00; null while the day isn't over. */
  moved: number | null;
  was_big: boolean | null;
}

export interface OpportunityMoment {
  at: string;
  average_chance: number;
  /** The conditions counted at this time. */
  counted: string[];
  readings: Opportunity[];
  skipped: string[];
}

export interface OpportunityState {
  status: "idle" | "running" | "done" | "failed";
  /** ``total`` is null until the list of stocks is known. */
  progress: { done: number; total: number | null } | null;
  error: string | null;
  result: { date: string; scanned_at: string; stocks: number; failed: string[]; moments: OpportunityMoment[] } | null;
  /** The newest decision time that has passed today, by the clock. */
  available: { date: string; at: string } | null;
  times: string[];
  lists: { watchlist: string[]; studied: string[] };
}

export interface ScannerKind {
  id: string;
  title: string;
  about: string;
  params: {
    name: string; label: string; default: number | string | boolean | null; min: number | null; max: number | null;
    whole: boolean;
    /** Empty means no limit. */
    optional: boolean;
    choices: [value: string, text: string][];
    /** Yes or no. */
    flag?: boolean;
  }[];
}

export interface SavedScanner {
  id: string;
  name: string;
  kind: string;
  params: Record<string, number | string | boolean | null>;
  rule: string;
  /** Why it can't be used any more, if so. */
  problem: string | null;
}

export type Universe = "fno" | "watchlist" | "studied" | "own";

export interface SavedPipeline {
  id: string;
  name: string;
  universe: Universe;
  symbols: string[];
  /** Scanner ids, in order. */
  steps: string[];
}

/** One stock as the liquidity scanner saw it. */
export interface LiquidityRecord {
  symbol: string;
  price: number | null;
  /** Rupees a day. */
  avg_traded_value: number | null;
  traded_value_source: "actual" | "estimated" | null;
  avg_volume: number | null;
  /** null: not known for that day. */
  fno: boolean | null;
  bid: number | null;
  ask: number | null;
  spread_bps: number | null;
  observations: number;
  lookback_days: number;
  passed: boolean;
  reasons: { code: string; text: string }[];
  data: { price: string; history: string; fno: string; quote: string };
  value: number | null;
}

/** One stock as the consolidation scanner saw it. Pressures are estimates from candle shapes. */
export interface ConsolidationRecord {
  symbol: string;
  timeframe: "2m" | "5m" | "15m" | "30m" | "1h" | "4h" | "1d" | "1w";
  atr_timeframe: string;
  unit: string;  // what a candle is called: sessions on daily candles
  signal_state: "Confirmed" | "Provisional" | null;
  consolidation_candles: number | null;
  consolidation_start_time: string | null;
  consolidation_end_time: string | null;
  confirmation_time: string | null;
  signal_age_candles: number | null;
  price: number | null;
  price_time: string | null;
  price_source: string;
  signal_type: string | null;
  signal: "breakout" | "breakdown" | "bullish_sweep" | "bearish_sweep" | null;
  direction: "Bullish" | "Bearish" | null;
  status: string;
  provisional: boolean;
  confirmation_date: string | null;
  event_date: string | null;
  signal_age: number | null;
  consolidation_start: string | null;
  consolidation_end: string | null;
  consolidation_sessions: number | null;
  support: number | null;
  resistance: number | null;
  width_pct: number | null;
  width_atr: number | null;
  efficiency: number | null;
  atr: number | null;
  level: number | null;
  distance_pct: number | null;
  distance_atr: number | null;
  proximity: string | null;
  dominance_score: number | null;
  dominance_class: string | null;
  bullish_pressure_pct: number | null;
  bearish_pressure_pct: number | null;
  zones: Record<"upper" | "middle" | "lower", { volume_pct: number; pressure: number | null }> | null;
  support_rejections: number | null;
  resistance_rejections: number | null;
  alignment: "Aligned" | "Neutral" | "Conflicting" | null;
  confirmation_volume_ratio: number | null;
  penetration_atr: number | null;
  close_penetration_atr: number | null;
  sweep_extreme: number | null;
  reclaim_date: string | null;
  volume_timeframe: string | null;
  volume_data_quality: string | null;
  passed: boolean;
  reasons: { code: string; text: string }[];
  value: number | null;
}

export interface PipelineRun {
  /** null: a selection that isn't saved. */
  name: string | null;
  date: string;
  until: string;
  scanned_at: string;
  stocks: number;
  failed: string[];
  steps: { id: string; name: string; kind: string; rule: string; in: number; out: number; dropped: { symbol: string; text: string }[]; unknown: string[];
    records?: LiquidityRecord[] | ConsolidationRecord[]; warnings?: string[] }[];
  passed: { symbol: string; price: number; values: Record<string, { value: number | null; text: string }> }[];
}

export interface ScannersState {
  status: "idle" | "running" | "done" | "failed";
  progress: { done: number; total: number | null } | null;
  error: string | null;
  result: PipelineRun | null;
  kinds: ScannerKind[];
  scanners: SavedScanner[];
  pipelines: SavedPipeline[];
  lists: { watchlist: string[]; studied: string[] };
}
