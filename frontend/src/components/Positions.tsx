import { clock, dateTime, day, num, rupees, tone, words } from "../format";
import type { Position } from "../types";
import { Badge } from "./ui";

/** "breakout:swing" -> "Breakout · Swing" */
export const runName = (name: string) => name.split(":").map(words).join(" · ");

export function PositionTable({ positions }: { positions: Position[] }) {
  const today = day(new Date(Date.now() + 5.5 * 3_600_000).toISOString()); // the date in India
  return (
    <div className="table-wrap" tabIndex={0} role="region" aria-label="Open positions">
      <table>
        <thead><tr><th>Stock</th><th>Strategy</th><th className="n">Qty</th><th className="n">Entry</th><th className="n">Last price</th>
          <th className="n">P&L</th><th className="n">Stop</th><th className="n">Target</th><th>Opened</th><th>State</th></tr></thead>
        <tbody>{positions.map((p) => (
          <tr key={p.id}>
            <td>{p.symbol}{p.side === "SELL" && <> <Badge>Short</Badge></>}</td><td className="nowrap">{runName(p.strategy)}</td>
            <td className="n">{p.qty}</td><td className="n">{num(p.entry_price)}</td><td className="n">{num(p.ltp)}</td>
            <td className={`n ${tone(p.pnl)}`}>{rupees(p.pnl)}</td>
            <td className="n">{num(p.stop)}{p.stop_on && <small className="muted"> {p.stop_on}</small>}</td><td className="n">{num(p.target)}</td>
            <td className="nowrap">{day(p.opened_at) === today ? clock(p.opened_at) : dateTime(p.opened_at)}</td>
            <td>{p.state === "OPEN" && p.overnight ? <Badge>Open, may stay overnight</Badge> : <Badge tone={p.state === "OPEN" ? "neutral" : "warning"}>{words(p.state)}</Badge>}</td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}
