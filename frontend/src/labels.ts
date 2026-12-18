import { natural, words } from "./format";
import type { Config, EntryRules, Profile, Timeframes, Trade } from "./types";

// The strategy names its roles after the scalping timeframes: "2m" is the execution
// timeframe, "5m" the pullback and "15m" the trend, whatever the profile really uses.
const ROLE: Record<string, keyof Timeframes> = { "2m": "EXECUTION", "5m": "PULLBACK", "15m": "TREND" };
const SCALPING: Timeframes = { TREND: "15m", PULLBACK: "5m", EXECUTION: "2m" };

export const timeframe = (role: string, tf?: Timeframes) => (ROLE[role] ? (tf ?? SCALPING)[ROLE[role]] ?? role : role);

const CONDITION: Record<string, string> = {
  sma20_above_sma200: "SMA 20 above SMA 200",
  sma20_rising: "SMA 20 rising",
  adx_above_min: "ADX above minimum",
  adx_rising: "ADX rising",
  plus_di_rising: "+DI rising",
  minus_di_falling: "−DI falling",
  plus_di_above_minus_di: "+DI above −DI",
};

export function condition(key: string, tf?: Timeframes): string {
  const [, role, rest] = key.match(/^(\d+m)_(.+)$/) ?? ["", "", key];
  return `${role ? `${timeframe(role, tf)} ` : ""}${CONDITION[rest] ?? words(rest)}`;
}

export const FILTER: Record<string, string> = {
  A: "+DI above −DI on all timeframes",
  B: "SMA 20 rising for several candles",
  C: "Candle size and stop distance",
  D: "Not too far from SMA 20",
  E: "Above a rising VWAP",
  F: "SMA 20 and SMA 200 far enough apart",
  G: "Room before resistance",
  H: "Volume",
  I: "Rising highs and lows",
  J: "Liquidity and costs",
};

/** Filter results come as a plain boolean or as {passed, ...values}. */
export const filterPassed = (f: unknown): boolean | null =>
  typeof f === "boolean" ? f : f && typeof f === "object" && "passed" in f ? Boolean((f as { passed: unknown }).passed) : null;

export const PHASE: Record<string, string> = {
  IDLE: "Waiting", SETUP: "Setup found", ENTRY_PENDING: "Entering", IN_TRADE: "In a trade",
};

export const STATUS: Record<string, string> = {
  NOT_STARTED: "Not started", TESTING: "Testing", REVIEW_PENDING: "Needs your review", APPROVED: "Approved", DISABLED: "Off",
};

export const EXIT_REASONS = [
  "STOP_LOSS", "TARGET", "TARGET_3R", "TARGET_4R", "TARGET_5R", "BREAKEVEN_STOP", "PROFIT_LOCK_STOP", "MOMENTUM_LOST",
  "SQUARE_OFF", "END_OF_DATA", "KILL_SWITCH",
];

/** Variants in the order they are configured, the baseline first. */
export function variantOrder(config?: Config) {
  const at = (id: string) => {
    const i = config?.variants.findIndex((v) => v.id === id) ?? -1;
    return i < 0 ? Infinity : i;
  };
  return (a: string, b: string) => (at(a) === at(b) ? natural(a, b) : at(a) - at(b));
}

/** "profile swing: Kite has no 7m history for EXECUTION" -> "Kite has no 7m history for EXECUTION" */
export const replayProblem = (p: Profile) => p.replay_problem?.replace(/^profile [^:]+: /, "") ?? "";

export const plain = (symbol: string) => symbol.replace(/^[A-Z]+:/, "");
export const plural = (n: number, one: string) => `${n} ${n === 1 ? one : `${one}s`}`;
export const tfText = (tf?: Timeframes) =>
  tf?.PULLBACK && tf.PULLBACK === tf.EXECUTION && !tf.TREND ? `${tf.EXECUTION} candles${tf.FALLBACK ? `, later ${tf.FALLBACK}` : ""}` : [[tf?.TREND, "trend"], [tf?.PULLBACK, "pullback"], [tf?.EXECUTION, "execution"]].filter(([v]) => v).map((x) => x.join(" ")).join(", ");

/** The name in the config for what the journal stores. Entries of one class can share an id: then no single name is right. */
export const strategyName = (id?: string | null, config?: Config) => {
  const named = config?.strategies.filter((s) => s.id === id) ?? [];
  return words(named.length === 1 ? named[0].name : id ?? "");
};
export const isHypothetical = (t: Pick<Trade, "mode">) => t.mode !== "REAL";

/** How long a setup can trigger an entry, for example "1 candle, ends at its low". */
export const setupRule = (r: EntryRules) =>
  `${plural(r.setup_valid_candles, "candle")}, ${r.setup_low_invalidates ? "ends at its low" : "survives its low"}`;
