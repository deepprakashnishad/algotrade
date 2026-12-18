import { useState } from "react";
import { num, pct, tone, words } from "../format";
import type { SessionComparison, SessionStats } from "../types";
import { Notice, Panel } from "./ui";

const plainNumber = (digits: number) => (x: number) => num(x, digits);
type Row = [keyof SessionStats, string, (x: number) => string, boolean?];
const ROWS: Row[] = [
  ["signals", "Signals", plainNumber(0)], ["trades", "Trades", plainNumber(0)],
  ["rejected", "Rejected signals", plainNumber(0)], ["session_blocked", "– by the session filter", plainNumber(0)],
  ["wins", "Won", plainNumber(0)], ["losses", "Lost", plainNumber(0)], ["win_rate", "Win rate", pct],
  ["gross_pnl", "Gross P&L", plainNumber(2), true], ["charges", "Costs", plainNumber(2)], ["net_pnl", "Net P&L", plainNumber(2), true],
  ["avg_win_rs", "Average win", plainNumber(2)], ["avg_loss_rs", "Average loss", plainNumber(2)],
  ["realized_rr", "Realised RR", plainNumber(2)], ["expectancy_net_r", "Average net R per trade", plainNumber(3), true],
  ["profit_factor", "Profit factor", plainNumber(2)], ["max_drawdown_r", "Largest drawdown, R", plainNumber(1)],
  ["max_consecutive_losses", "Losses in a row", plainNumber(0)], ["avg_duration_s", "Average duration, min", (x) => num(x / 60, 0)],
  ["avg_trades_per_day", "Trades per day", plainNumber(2)], ["net_per_hour", "Net P&L per trading hour", plainNumber(2), true],
  ["avg_mfe_r", "Average best point, R", plainNumber(2)], ["avg_mae_r", "Average worst point, R", plainNumber(2)],
];
const VIEWS = [["independent", "Each session on its own", "One replay per column, with entries allowed only in that session."],
  ["attribution", "Trades by entry session", "One replay with every session allowed. Its trades are grouped by the session they were entered in."]] as const;
const SAMPLES = [["ALL", "All days"], ["IN_SAMPLE", "In sample"], ["OUT_OF_SAMPLE", "Out of sample"]] as const;

/** The same strategy in each market session, from a replay started with the comparison. */
export function SessionsPanel({ data: c }: { data: SessionComparison }) {
  const [view, setView] = useState<(typeof VIEWS)[number][0]>("independent");
  const [sample, setSample] = useState<string>("ALL");
  const columns = c[view].filter((s) => s.sample === sample);
  const samples = SAMPLES.filter(([s]) => c[view].some((x) => x.sample === s));
  const small = columns.filter((s) => s.sample_warning).map((s) => words(s.session));
  return (
    <Panel title="Market sessions" note={c.sessions.map((s) => `${words(s.name)} ${s.start}–${s.end}`).join(", ")}>
      <div className="tabs" role="group" aria-label="Session view">
        {VIEWS.map(([v, text]) => <button key={v} aria-pressed={v === view} onClick={() => setView(v)}>{text}</button>)}
      </div>
      <p className="note">{VIEWS.find(([v]) => v === view)![2]}{c.target_rr && ` The strategy aims for ${c.target_rr}; realised RR is what it got.`}</p>
      {samples.length > 1 && (
        <div className="tabs" role="group" aria-label="Days compared">
          {samples.map(([s, text]) => <button key={s} aria-pressed={s === sample} onClick={() => setSample(s)}>{text}</button>)}
        </div>
      )}
      {small.length > 0 && <Notice tone="warning">Under 30 trades, too few to judge: {small.join(", ")}.</Notice>}
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Sessions compared">
        <table>
          <thead><tr><th>Metric</th>{columns.map((s) => <th key={s.session} className="n">{words(s.session)}</th>)}</tr></thead>
          <tbody>{ROWS.map(([key, label, show, coloured]) => (
            <tr key={key}><td>{label}</td>{columns.map((s) => {
              const x = s[key] as number | null | undefined;
              return <td key={s.session} className={`n ${coloured ? tone(x) : ""}`}>{x === null || x === undefined ? "–" : show(x)}</td>;
            })}</tr>
          ))}</tbody>
        </table>
      </div>
      <section><h3>What this supports</h3>
        <ul className="plain">{c.findings.map((f) => <li key={f.session}><strong>{words(f.session)}:</strong> {f.notes.join(" ")}</li>)}</ul>
        <p>{c.conclusion}</p>
        <p className="note">These are statements about the past days replayed, not a recommendation.</p>
      </section>
    </Panel>
  );
}
