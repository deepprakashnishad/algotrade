import { useState } from "react";
import { dateTime, num } from "../format";
import type { ConsolidationRecord, LiquidityRecord, PipelineRun } from "../types";
import { ConsolidationDetails } from "./Consolidation";
import { ChartFrame } from "./charts";
import { LiquidityDetails } from "./Liquidity";
import { Empty, Notice, Panel } from "./ui";

/** How many stocks each scanner left, and the stocks at the end with the values that let them through. */
export function PipelineResult({ result }: { result: PipelineRun }) {
  const [sort, setSort] = useState<{ by: string; down: boolean } | null>(null);  // null: the order of the run
  const rows = !sort ? result.passed : [...result.passed].sort((a, b) => {
    const order = sort.by === "symbol" ? a.symbol.localeCompare(b.symbol)
      : sort.by === "price" ? a.price - b.price : (a.values[sort.by].value ?? Infinity) - (b.values[sort.by].value ?? Infinity) || 0;
    return sort.down ? -order : order;
  });
  const head = (by: string, text: string, title?: string) => (
    <th key={by} className={by === "symbol" ? "" : "n"} title={title} aria-sort={sort?.by === by ? (sort.down ? "descending" : "ascending") : undefined}>
      <button className="sort" onClick={() => setSort({ by, down: sort?.by === by ? !sort.down : by !== "symbol" })}>{text}{sort?.by === by && (sort.down ? " ↓" : " ↑")}</button>
    </th>
  );
  return (
    <>
      <Panel title={`${result.name ?? "Selected scanners"}: ${result.passed.length} of ${result.stocks} stocks`}
        note={`Prices until ${result.until} on ${result.date}. Run ${dateTime(result.scanned_at)}.`}>
        {result.failed.length > 0 && <Notice tone="warning">Kite sent no prices for {result.failed.join(", ")}. Run it again to try once more.</Notice>}
        {rows.length === 0 ? <Empty>No stock passed every scanner.</Empty> : (
          <div className="table-wrap" tabIndex={0} role="region" aria-label="Stocks that passed">
            <table>
              <thead><tr>{head("symbol", "Stock")}{head("price", "Price")}{result.steps.map((s) => head(s.id, s.name, s.rule))}</tr></thead>
              <tbody>{rows.map((r) => (
                <tr key={r.symbol}><td>{r.symbol}</td><td className="n">₹{num(r.price)}</td>
                  {result.steps.map((s) => <td key={s.id} className="n">{r.values[s.id].text}</td>)}</tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </Panel>
      {result.steps.map((s) => s.records && (s.kind === "consolidation"
        ? <ConsolidationDetails key={s.id} name={s.name} records={s.records as ConsolidationRecord[]} warnings={s.warnings ?? []} />
        : <LiquidityDetails key={s.id} name={s.name} records={s.records as LiquidityRecord[]} warnings={s.warnings ?? []} />))}
      <div className="panel"><Funnel result={result} /></div>
      {result.steps.some((s) => !s.records) && <Panel title="Dropped by each scanner" note="With the value that was measured">
        {result.steps.filter((s) => !s.records).map((s) => {
          const n = s.dropped.length + s.unknown.length;
          return (
            <details key={s.id}>
              <summary>{s.name}: {n} dropped</summary>
              {s.dropped.length > 0 && <p className="note">{s.dropped.map((d) => `${d.symbol} ${d.text}`).join(", ")}</p>}
              {s.unknown.length > 0 && <p className="note">Not enough prices to judge: {s.unknown.join(", ")}</p>}
            </details>
          );
        })}
      </Panel>}
    </>
  );
}

function Funnel({ result }: { result: PipelineRun }) {
  const loaded = result.stocks - result.failed.length;
  const rows = [{ id: "", name: "Start", rule: "Stocks with prices", out: loaded, in: loaded }, ...result.steps];
  return (
    <ChartFrame title="Stocks left after each scanner" head={["Scanner", "Stocks left", "Dropped"]} rows={rows.map((s) => [s.name, s.out, s.in - s.out])}>
      <ul className="bars named wide">
        {rows.map((s) => (
          <li key={s.id} tabIndex={0} aria-label={`${s.name}: ${s.out} stocks left, ${s.in - s.out} dropped. ${s.rule}`}>
            <span className="bar-name">{s.name}</span>
            <span className="bar-track"><i className="bar pos" style={{ left: 0, width: `${loaded ? (s.out / loaded) * 100 : 0}%`, minWidth: s.out ? undefined : 0 }} /></span>
            <span className="bar-value">{s.out}</span>
            <span className="tooltip" aria-hidden="true"><strong>{s.out} left</strong><span>{s.rule}</span><span>{s.in - s.out} dropped</span></span>
          </li>
        ))}
      </ul>
    </ChartFrame>
  );
}
