import { num, pct, r, rupees, tone } from "../format";
import type { Group, Metrics } from "../types";
import { Stat } from "./ui";

export function Tiles({ metrics: m }: { metrics: Metrics }) {
  return (
    <dl className="stats">
      <Stat label="Trades" value={m.trades} hint={m.trades ? `${m.wins ?? 0} won, ${m.losses ?? 0} lost` : undefined} />
      <Stat label="Average per trade" value={r(m.expectancy_net_r)} tone={tone(m.expectancy_net_r)} hint="after charges" />
      <Stat label="Total" value={r(m.total_net_r)} tone={tone(m.total_net_r)} hint={rupees(m.net_pnl)} />
      <Stat label="Win rate" value={pct(m.win_rate)} />
      <Stat label="Profit factor" value={num(m.profit_factor)} hint="profit ÷ loss" />
      <Stat label="Largest drawdown" value={m.max_drawdown_r === undefined ? "–" : `${num(Math.abs(m.max_drawdown_r))} R`} />
      <Stat label="Losses in a row" value={m.max_consecutive_losses ?? "–"} hint="longest run" />
      <Stat label="Charges" value={m.charges === undefined ? "–" : `₹${num(m.charges)}`} />
    </dl>
  );
}

export function GroupTable({ rows, name, label = (g) => g }: { rows: Group[]; name: string; label?: (g: string) => string }) {
  return (
    <div className="table-wrap" tabIndex={0} role="region" aria-label={`Results by ${name.toLowerCase()}`}>
      <table>
        <thead><tr><th>{name}</th>{["Trades", "Win rate", "Avg net R", "Total R", "Net P&L"].map((h) => <th key={h} className="n">{h}</th>)}</tr></thead>
        <tbody>{rows.map((g) => (
          <tr key={g.group}>
            <td>{label(g.group)}</td><td className="n">{g.trades}</td><td className="n">{pct(g.win_rate)}</td>
            <td className={`n ${tone(g.expectancy_net_r)}`}>{r(g.expectancy_net_r)}</td>
            <td className={`n ${tone(g.total_net_r)}`}>{r(g.total_net_r)}</td>
            <td className={`n ${tone(g.net_pnl)}`}>{rupees(g.net_pnl)}</td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}
