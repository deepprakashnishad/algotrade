import { useState } from "react";
import { NONE, num } from "../format";
import type { LiquidityRecord } from "../types";
import { Empty, Notice, Panel } from "./ui";

/** Rows before "Show all". */
const FIRST = 25;
const whole = (x: number | null) => num(x, 0);
const missing = (r: LiquidityRecord) => r.data.price !== "ok" || r.data.history !== "ok" || r.data.fno !== "ok" || !["ok", "not_requested"].includes(r.data.quote);

/** What was missing for a stock, in words. */
const gaps = (r: LiquidityRecord) => [
  r.data.price !== "ok" && "price",
  r.data.history === "price_break" ? "unexplained price jump" : r.data.history !== "ok" && `${r.observations} of ${r.lookback_days} days`,
  r.data.fno !== "ok" && "F&O list of that day",
  !["ok", "not_requested"].includes(r.data.quote) && `quote (${r.data.quote})`,
].filter(Boolean).join(", ");

const VIEWS = {
  passed: ["Passed", (r: LiquidityRecord) => r.passed],
  rejected: ["Rejected", (r: LiquidityRecord) => !r.passed],
  missing: ["Missing data", missing],
} as const;

/** Every stock the liquidity scanner looked at, with the reasons for a rejection. */
export function LiquidityDetails({ name, records, warnings }: { name: string; records: LiquidityRecord[]; warnings: string[] }) {
  const [view, setView] = useState<keyof typeof VIEWS>(records.some((r) => r.passed) ? "passed" : "rejected");
  const [all, setAll] = useState(false);
  const rows = records.filter(VIEWS[view][1]);
  const shown = all ? rows : rows.slice(0, FIRST);
  const quotes = records.some((r) => r.data.quote !== "not_requested");
  return (
    <Panel title={`${name}: all stocks`} note="Averages of completed days. Traded value is estimated as close × volume."
      actions={<div className="tabs" role="group" aria-label={`Stocks shown for ${name}`}>{(Object.keys(VIEWS) as (keyof typeof VIEWS)[]).map((v) => (
        <button key={v} aria-pressed={v === view} onClick={() => { setView(v); setAll(false); }}>{VIEWS[v][0]} ({records.filter(VIEWS[v][1]).length})</button>
      ))}</div>}>
      {warnings.map((w) => <Notice key={w} tone="warning">{w}</Notice>)}
      {rows.length === 0 ? <Empty>No stock here.</Empty> : (
        <div className="table-wrap" tabIndex={0} role="region" aria-label={`${name}: ${VIEWS[view][0]}`}>
          <table>
            <thead><tr>
              <th>Stock</th><th className="n">Price</th><th className="n">Traded a day</th><th className="n">Shares a day</th><th>F&O</th>
              {quotes && <><th className="n">Bid</th><th className="n">Ask</th><th className="n">Spread</th></>}
              <th className="n">Days</th>{view === "rejected" && <th>Why rejected</th>}{view === "missing" && <th>Missing</th>}
            </tr></thead>
            <tbody>{shown.map((r) => (
              <tr key={r.symbol}>
                <td className="nowrap">{r.symbol}</td>
                <td className="n">{r.price === null ? NONE : `₹${num(r.price)}`}</td>
                <td className="n">{r.avg_traded_value === null ? NONE : `₹${num(r.avg_traded_value / 1e7, 1)} cr`}</td>
                <td className="n">{whole(r.avg_volume)}</td>
                <td>{r.fno === null ? "Not known" : r.fno ? "Yes" : "No"}</td>
                {quotes && <><td className="n">{num(r.bid)}</td><td className="n">{num(r.ask)}</td>
                  <td className="n">{r.spread_bps === null ? "Not available" : `${num(r.spread_bps, 1)} bps`}</td></>}
                <td className="n">{r.observations} of {r.lookback_days}</td>
                {view === "rejected" && <td>{r.reasons.map((x) => x.text).join("; ")}</td>}
                {view === "missing" && <td>{gaps(r)}</td>}
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      {rows.length > FIRST && <button className="quiet" onClick={() => setAll(!all)}>{all ? `Show the first ${FIRST}` : `Show all ${rows.length}`}</button>}
    </Panel>
  );
}
