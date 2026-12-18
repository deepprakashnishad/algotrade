import { Fragment, useState } from "react";
import { NONE, num } from "../format";
import type { ConsolidationRecord } from "../types";
import { Badge, Empty, Notice, Panel, type Tone } from "./ui";

type Row = ConsolidationRecord;
const FIRST = 25;
const STORE = "consolidation-sort";
const atr = (x: number | null) => (x === null ? NONE : `${num(x)} ATR`);
const share = (x: number | null) => (x === null ? NONE : `${num(x, 0)}%`);
const score = (x: number | null) => (x === null ? NONE : `${x > 0 ? "+" : ""}${num(x, 1)}`);
const capital = (s: string) => s.replace(/\b[a-z]/g, (c) => c.toUpperCase());
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const longDay = (d: string | null) => (d ? `${Number(d.slice(8, 10))} ${MONTHS[Number(d.slice(5, 7)) - 1]} ${d.slice(0, 4)}` : NONE);
const TIMEFRAMES: Record<string, string> = {
  "2m": "2-minute", "5m": "5-minute", "15m": "15-minute", "30m": "30-minute", "1h": "1-hour", "4h": "4-hour", "1d": "Daily", "1w": "Weekly",
};
const intraday = (tf: string) => tf !== "1d" && tf !== "1w";
/** A candle by its key: the date, the week's Monday, or the start time of an intraday candle. */
const when = (key: string | null, tf: string) =>
  !key ? NONE : tf === "1w" ? `Week of ${longDay(key)}` : intraday(tf) ? `${longDay(key)} ${key.slice(11, 16)}` : longDay(key);
const stamp = (iso: string | null) => (iso ? `${iso.slice(0, 10)} ${iso.slice(11, 16)}` : NONE);
const ALIGN: Record<string, Tone> = { Aligned: "good", Neutral: "neutral", Conflicting: "warning" };
const ALIGN_ORDER: Record<string, number> = { Aligned: 0, Neutral: 1, Conflicting: 2 };
const sweep = (r: Row) => r.signal === "bullish_sweep" || r.signal === "bearish_sweep";
/** A breakout's own close beyond the level, or how far a sweep went beyond it. */
const penetration = (r: Row) => (sweep(r) ? r.penetration_atr : r.close_penetration_atr);

/** The status in one word, from the scanner's own status. */
function state(r: Row): [string, Tone] {
  if (r.status === "Invalidated" || r.status === "Expired") return [r.status, "neutral"];
  if (r.status === "Extended") return [r.status, "warning"];
  if (r.signal && r.status.endsWith("confirmed")) return ["Confirmed", "info"];
  return [r.status, "neutral"];
}

/** Sortable values, never the text on screen. ``first``: the direction of the first click. */
const SORTS: Record<string, { value: (r: Row) => number | string | null; first: "up" | "down" }> = {
  symbol: { value: (r) => r.symbol, first: "up" },
  signal: { value: (r) => r.signal_type, first: "up" },
  date: { value: (r) => r.confirmation_date, first: "down" },
  age: { value: (r) => r.signal_age, first: "up" },
  distance: { value: (r) => r.distance_atr, first: "up" },
  duration: { value: (r) => r.consolidation_candles, first: "down" },
  width: { value: (r) => r.width_atr, first: "up" },
  efficiency: { value: (r) => r.efficiency, first: "up" },
  dominance: { value: (r) => r.dominance_score, first: "down" },  // signed: bullish first, not the strongest either way
  alignment: { value: (r) => (r.alignment ? ALIGN_ORDER[r.alignment] : null), first: "up" },
  volume: { value: (r) => r.confirmation_volume_ratio, first: "down" },
  breakout_penetration: { value: (r) => (sweep(r) ? null : r.close_penetration_atr), first: "down" },
  sweep_penetration: { value: (r) => (sweep(r) ? r.penetration_atr : null), first: "down" },
};
type Sort = { by: string; down: boolean } | null;  // null: the scanner's own order

function saved(): Sort {
  try {
    const s = JSON.parse(localStorage.getItem(STORE) ?? "null");
    return s && SORTS[s.by] && typeof s.down === "boolean" ? { by: s.by, down: s.down } : null;
  } catch {
    return null;
  }
}

/** Missing or inapplicable values last, whichever the direction. */
function sorted(rows: Row[], sort: Sort): Row[] {
  if (!sort) return rows;
  const value = SORTS[sort.by].value;
  return [...rows].sort((a, b) => {
    const x = value(a), y = value(b);
    if (x === null || y === null) return x === null ? (y === null ? 0 : 1) : -1;
    const order = typeof x === "string" ? x.localeCompare(y as string) : x - (y as number);
    return (sort.down ? -order : order) || a.symbol.localeCompare(b.symbol);
  });
}

const TIPS = {
  signal: "Breakout or breakdown of the range, or a sweep beyond one edge that closed back inside",
  date: "The candle that confirmed the signal: the breakout's own close, or the close back inside after a sweep. Intraday candles by their start time",
  age: "Candles of the scanner's timeframe since the confirmation (sessions on daily candles): the current candle is 0",
  level: "The edge of the range the signal is about: broken for a breakout, swept and reclaimed for a sweep",
  distance: "How far the price is from the level, in ATR (average true range before the event)",
  duration: "Completed candles of the scanner's timeframe in the range (sessions on daily candles)",
  width: "Highest high minus lowest low of the range, in ATR",
  efficiency: "Net change of the closes over the sum of their moves: 0 sideways, 1 a straight line",
  penetration: "Breakout: how far its close went beyond the level. Sweep: how far the price went beyond it. In ATR",
  volume: "Volume of the confirmation candle against the average of the 20 candles before it, per minute so that a shortened closing candle compares fairly",
  dominance: "Estimated from where 15-minute candles closed within their range, weighted by volume, from -100 to +100. Not real buy and sell volume",
  alignment: "Whether the estimated volume pressure points the same way as the signal",
};

/** Every stock the consolidation scanner looked at: its signal, the range, and the volume inside it. */
export function ConsolidationDetails({ name, records, warnings }: { name: string; records: Row[]; warnings: string[] }) {
  const [view, setView] = useState<keyof typeof VIEWS>(records.some((r) => r.passed) ? "passed" : "signals");
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [sort, setSortState] = useState<Sort>(saved);
  const setSort = (s: Sort) => {
    setSortState(s);
    if (s) localStorage.setItem(STORE, JSON.stringify(s));
    else localStorage.removeItem(STORE);
  };
  const rows = sorted(records.filter(VIEWS[view][1]), sort);
  const shown = all ? rows : rows.slice(0, FIRST);
  const why = view !== "passed";
  const button = (by: string, text: string) => (
    <button className="sort" onClick={() => setSort({ by, down: sort?.by === by ? !sort.down : SORTS[by].first === "down" })}>
      {text}{sort?.by === by && (sort.down ? " ↓" : " ↑")}</button>
  );
  const head = (by: string | null, text: string, tip?: string, n = true) => (
    <th className={n ? "n" : ""} title={tip} aria-sort={by && sort?.by === by ? (sort.down ? "descending" : "ascending") : undefined}>
      {by ? button(by, text) : text}</th>
  );
  const pen = sort?.by === "breakout_penetration" || sort?.by === "sweep_penetration";
  const tf = records[0]?.timeframe ?? "1d";
  return (
    <Panel title={`${name}: all stocks, ${TIMEFRAMES[tf] ?? tf} candles`}
      note="Daily ranges and what broke them. Volume pressure is estimated from candle shapes, not from real buy and sell volume. Not an entry signal."
      actions={<div className="tabs" role="group" aria-label={`Stocks shown for ${name}`}>{(Object.keys(VIEWS) as (keyof typeof VIEWS)[]).map((v) => (
        <button key={v} aria-pressed={v === view} onClick={() => { setView(v); setAll(false); }}>{VIEWS[v][0]} ({records.filter(VIEWS[v][1]).length})</button>
      ))}</div>}>
      {warnings.map((w) => <Notice key={w} tone="warning">{w}</Notice>)}
      {sort && <p className="note">Sorted by a column. <button className="link" onClick={() => setSort(null)}>Back to the scanner's order</button></p>}
      {rows.length === 0 ? <Empty>No stock here.</Empty> : (
        <div className="table-wrap sticky" tabIndex={0} role="region" aria-label={`${name}: ${VIEWS[view][0]}`}>
          <table className="compact consolidation">
            <thead><tr>
              {head("symbol", "Stock", undefined, false)}{head("signal", "Signal", TIPS.signal, false)}{head(null, "Status", undefined, false)}
              {head("date", "Signal date", TIPS.date)}{head("age", "Age", TIPS.age)}{head(null, "Price")}{head(null, "Level", TIPS.level)}
              {head("distance", "Distance", TIPS.distance)}{head("duration", "Consolidation", TIPS.duration)}{head("width", "Range width", TIPS.width)}
              {head("efficiency", "Efficiency", TIPS.efficiency)}
              <th className="n" title={TIPS.penetration} aria-sort={pen ? (sort!.down ? "descending" : "ascending") : undefined}>
                Penetration: {button("breakout_penetration", "breakout")} / {button("sweep_penetration", "sweep")}</th>
              {head("volume", "Volume ratio", TIPS.volume)}{head("dominance", "Volume pressure", TIPS.dominance)}
              {head("alignment", "Alignment", TIPS.alignment, false)}
              {why && head(null, "Why not", undefined, false)}
            </tr></thead>
            <tbody>{shown.map((r) => {
              const expanded = open === r.symbol;
              const [label, tone] = state(r);
              return (
                <Fragment key={r.symbol}>
                  <tr className={expanded ? "open" : ""}>
                    <td className="nowrap"><button className="link" aria-expanded={expanded} onClick={() => setOpen(expanded ? null : r.symbol)}>
                      <span aria-hidden="true">{expanded ? "▾ " : "▸ "}</span>{r.symbol}</button></td>
                    <td className={r.signal_type ? `signal ${r.direction === "Bullish" ? "up" : "down"}` : ""}>{r.signal_type ? capital(r.signal_type) : NONE}</td>
                    <td><div className="badges"><Badge tone={tone}>{label}</Badge>{r.provisional && <Badge tone="warning">Provisional</Badge>}</div></td>
                    <td className="n nowrap">{when(r.confirmation_date, r.timeframe)}</td>
                    <td className="n">{r.signal_age === null ? NONE : r.signal_age}</td>
                    <td className="n" title={r.price_time ? `${r.price_source}, ${r.price_time.slice(0, 10)} ${r.price_time.slice(11, 16)}` : undefined}>{r.price === null ? NONE : `₹${num(r.price)}`}</td>
                    <td className="n">{r.level === null ? NONE : `₹${num(r.level)}`}</td>
                    <td className="n" title={r.proximity ?? undefined}>{atr(r.distance_atr)}</td>
                    <td className="n">{r.consolidation_candles === null ? NONE : `${r.consolidation_candles} ${r.unit}`}</td>
                    <td className="n">{atr(r.width_atr)}</td>
                    <td className="n">{r.efficiency === null ? NONE : num(r.efficiency, 4)}</td>
                    <td className="n">{atr(penetration(r))}</td>
                    <td className="n">{r.confirmation_volume_ratio === null ? NONE : `${num(r.confirmation_volume_ratio)}x`}</td>
                    <td className="n">{r.dominance_class === null ? NONE : `${score(r.dominance_score)} (${capital(r.dominance_class)})`}</td>
                    <td>{r.alignment ? <Badge tone={ALIGN[r.alignment]}>{r.alignment}</Badge> : NONE}</td>
                    {why && <td className="why">{r.reasons.length ? r.reasons.map((x) => x.text).join("; ") : NONE}</td>}
                  </tr>
                  {expanded && <tr className="detail"><td colSpan={why ? 16 : 15}><Detail r={r} /></td></tr>}
                </Fragment>
              );
            })}</tbody>
          </table>
        </div>
      )}
      {rows.length > FIRST && <button className="quiet" onClick={() => setAll(!all)}>{all ? `Show the first ${FIRST}` : `Show all ${rows.length}`}</button>}
    </Panel>
  );
}

const VIEWS = {
  passed: ["Passed", (r: Row) => r.passed],
  signals: ["Other signals", (r: Row) => !r.passed && r.signal !== null],
  rest: ["No signal", (r: Row) => r.signal === null],
} as const;

function Detail({ r }: { r: Row }) {
  const item = (label: string, value: string) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>;
  return (
    <div className="columns-3">
      <section><h3>Signal</h3><dl className="settings">
        {item("Status", r.signal_state ? `${r.status} (${r.signal_state.toLowerCase()})` : r.status)}
        {item("Timeframe", `${TIMEFRAMES[r.timeframe] ?? r.timeframe} candles; ATR of the same`)}
        {item("Direction", r.direction ?? NONE)}
        {item(`First ${r.timeframe === "1d" ? "session" : "candle"} beyond`, when(r.event_date, r.timeframe))}
        {item("Confirmed", r.confirmation_time ? `${when(r.confirmation_date, r.timeframe)}, final at ${stamp(r.confirmation_time)}` : NONE)}
        {item("Age", r.signal_age_candles === null ? NONE : `${r.signal_age_candles} ${r.unit}`)}
        {item(sweep(r) ? "Beyond the level by" : "Close beyond the level", atr(penetration(r)))}
        {sweep(r) && item(r.signal === "bullish_sweep" ? "Lowest price" : "Highest price", r.sweep_extreme === null ? NONE : `₹${num(r.sweep_extreme)}`)}
        {item("Confirmation volume", r.confirmation_volume_ratio === null ? NONE : `${num(r.confirmation_volume_ratio)}x the 20-candle average`)}
        {item("Price", r.price === null ? NONE : `₹${num(r.price)} at ${stamp(r.price_time)}, ${r.price_source}`)}
        {item("From the level", r.distance_pct === null ? NONE : `${num(r.distance_pct)}%, ${atr(r.distance_atr)}`)}
      </dl></section>
      <section><h3>Range</h3><dl className="settings">
        {item(r.timeframe === "1d" ? "Sessions" : "Candles", r.consolidation_start_time
          ? `${r.consolidation_candles}, ${stamp(r.consolidation_start_time)} to ${stamp(r.consolidation_end_time)}` : NONE)}
        {item("Support", r.support === null ? NONE : `₹${num(r.support)}`)}
        {item("Resistance", r.resistance === null ? NONE : `₹${num(r.resistance)}`)}
        {item("Width", r.width_pct === null ? NONE : `${num(r.width_pct)}%, ${atr(r.width_atr)}`)}
        {item("Price efficiency", r.efficiency === null ? NONE : num(r.efficiency, 4))}
        {item("ATR before the event", r.atr === null ? NONE : `₹${num(r.atr)}`)}
      </dl></section>
      <section><h3>Volume in the range (estimated)</h3><dl className="settings">
        {item("Pressure", r.dominance_score === null ? NONE : `${score(r.dominance_score)}: ${share(r.bullish_pressure_pct)} bullish, ${share(r.bearish_pressure_pct)} bearish`)}
        {(["upper", "middle", "lower"] as const).map((z) => item(`${z[0].toUpperCase()}${z.slice(1)} third`, r.zones
          ? `${share(r.zones[z].volume_pct)} of volume, pressure ${score(r.zones[z].pressure)}` : NONE))}
        {item("Rejections off support", r.support_rejections === null ? NONE : String(r.support_rejections))}
        {item("Rejections off resistance", r.resistance_rejections === null ? NONE : String(r.resistance_rejections))}
        {item("Candles", r.volume_timeframe ? `${TIMEFRAMES[r.volume_timeframe === "daily" ? "1d" : r.volume_timeframe] ?? r.volume_timeframe}: ${r.volume_data_quality}` : NONE)}
      </dl>
      <p className="note">Where the volume traded is approximated from each candle's typical price. Volume near a boundary alone says nothing about who was buying or selling.</p>
      </section>
    </div>
  );
}
