import { num, pct } from "../format";
import type { Opportunity, OpportunityMoment } from "../types";
import { ChartFrame } from "./charts";
import { Badge, Check } from "./ui";

/** Share of the price, always without a sign: the scanner knows no direction. */
export const move = (x: number | null) => (x === null ? "–" : `${num(x * 100)}%`);

/** What each condition compares; the top fifth of the stock's own past days counts as true. */
export const CONDITIONS: Record<string, [short: string, text: string]> = {
  "relative volume": ["Volume", "More shares traded since the open than usual at this time"],
  "range so far": ["Range", "The distance between today's high and low is wide"],
  "size of gap": ["Gap", "It opened far from the last close"],
  "size of day move": ["Day move", "The price is far from the last close"],
  "index: size of move": ["NIFTY", "NIFTY itself has moved a lot. Not counted at 11:15, where it made no reliable difference"],
  "yesterday's range": ["Yesterday", "Yesterday was a wide day"],
};
const short = (name: string) => CONDITIONS[name]?.[0] ?? name;

export const reasons = (r: Opportunity) => {
  const yes = Object.keys(r.conditions).filter((n) => r.conditions[n]).map(short);
  return `${yes.length ? yes.join(", ") : "No condition true"}${r.narrow ? "; quiet last 5 days" : ""}`;
};

interface Row { label: string; value: number; mark: number; text: string; lines: string[] }

/** Bars from zero with a reference line or a mark per row. One hue: the length is the message. */
function Bars({ title, note, rows, top, head, markName }: {
  title: string; note: string; rows: Row[]; top: number; head: string[]; markName: string;
}) {
  const at = (v: number) => `${Math.min(100, (v / top) * 100)}%`;
  return (
    <ChartFrame title={title} note={note} head={head} rows={rows.map((b) => [b.label, b.text, ...b.lines.slice(-1)])}>
      <p className="key" aria-hidden="true"><i className="key-bar" />{head[1]}<i className="key-mark" />{markName}</p>
      <ul className="bars named">
        {rows.map((b) => (
          <li key={b.label} tabIndex={0} aria-label={`${b.label}: ${b.text}. ${b.lines.join(". ")}`}>
            <span className="bar-name">{b.label}</span>
            <span className="bar-track">
              <i className="bar pos" style={{ left: 0, width: at(b.value) }} />
              <i className="bar-mark" style={{ left: at(b.mark) }} />
            </span>
            <span className="bar-value">{b.text}</span>
            <span className="tooltip" aria-hidden="true"><strong>{b.text}</strong>{b.lines.map((x) => <span key={x}>{x}</span>)}</span>
          </li>
        ))}
      </ul>
    </ChartFrame>
  );
}

export const ChanceChart = ({ moment }: { moment: OpportunityMoment }) => (
  <Bars title="Chance of a big move until 15:00" note="Big means at least twice the stock's usual move. Up or down is not known."
    head={["Stock", "Chance", "Why"]} markName={`average day, ${pct(moment.average_chance)}`} top={0.3}
    rows={moment.readings.map((r) => ({ label: r.symbol, value: r.chance, mark: moment.average_chance, text: pct(r.chance), lines: [reasons(r)] }))} />
);

/** ``top``: shared by all times of the day, so switching between them doesn't change the scale. */
export const MoveChart = ({ moment, top }: { moment: OpportunityMoment; top: number }) => (
  <Bars title="Expected size of the move" note="Average move on days like this one, up or down. Same order."
    head={["Stock", "Expected", "Usual"]} markName="the stock's usual move" top={top}
    rows={moment.readings.map((r) => ({ label: r.symbol, value: r.expected, mark: r.usual, text: move(r.expected), lines: [`Big from ${move(r.big_from)}`, `Usual ${move(r.usual)}`] }))} />
);

export function OpportunityTable({ moment }: { moment: OpportunityMoment }) {
  const over = moment.readings.some((r) => r.moved !== null);
  return (
    <div className="table-wrap" tabIndex={0} role="region" aria-label="Stocks and conditions">
      <table>
        <thead><tr>
          <th>Stock</th><th className="n">Chance of big</th>
          {moment.counted.map((c) => <th key={c} className="c" title={CONDITIONS[c]?.[1]}>{short(c)}</th>)}
          <th className="c" title="The last 5 days were unusually quiet, which lowers the chance">Quiet 5 days</th>
          <th className="n">Usual</th><th className="n">Expected</th><th className="n">Big from</th>
          {over && <th className="n">Really moved</th>}
        </tr></thead>
        <tbody>{moment.readings.map((r) => (
          <tr key={r.symbol}>
            <td className="nowrap">{r.symbol}</td><td className="n">{pct(r.chance)}</td>
            {moment.counted.map((c) => <td key={c} className="c">{r.conditions[c] ? <Check ok /> : <span className="muted">·<span className="sr-only">no</span></span>}</td>)}
            <td className="c">{r.narrow ? "Yes" : <span className="muted">·<span className="sr-only">no</span></span>}</td>
            <td className="n">{move(r.usual)}</td><td className="n">{move(r.expected)}</td><td className="n">{move(r.big_from)}</td>
            {over && <td className="n">{r.was_big && <Badge tone="info">Big</Badge>} {move(r.moved)}</td>}
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}
