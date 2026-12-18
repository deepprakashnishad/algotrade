import { useEffect, useId, useRef, useState } from "react";
import { useSetups } from "../api";
import { clock, dateTime, num, rupees, signed, tone, words } from "../format";
import { plural } from "../labels";
import type { Setup, SetupDetails } from "../types";
import { ChartFrame, useWidth } from "./charts";
import { Select } from "./Filters";
import { Badge, Empty, Loaded, Panel, Stat, type Tone } from "./ui";

const TONE: Record<string, Tone> = { TARGET_HIT: "good", STOP_LOSS_HIT: "critical", IN_TRADE: "info", OPTION_SIGNAL: "info" };
const EVENT: Record<string, string> = { STOP_LOSS_HIT: "Stop-loss hit", IN_TRADE: "In a trade", SESSION_EXIT: "Closed at square-off" };
export const outcomeText = (code: string) => EVENT[code] ?? words(code);
/** Codes become words; a sentence from the risk check stays as it is. */
const reasonText = (reason: string) => (/^[A-Z0-9_]+$/.test(reason) ? words(reason) : reason);

const PAD = { left: 8, top: 14, bottom: 24 };
const HEIGHT = 280;

/** Labels at the right edge, moved apart where they would overlap. */
export function spread(wanted: number[], gap = 14): number[] {
  const order = wanted.map((y, i) => ({ y, i })).sort((a, b) => a.y - b.y);
  order.forEach((o, n) => n && (o.y = Math.max(o.y, order[n - 1].y + gap)));
  const out: number[] = [];
  order.forEach((o) => (out[o.i] = o.y));
  return out;
}

/** The candles a setup was decided on, with its pair, range and, if there was a trade, its prices. */
export function SetupChart({ setup: s }: { setup: SetupDetails }) {
  const [ref, width] = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const id = useId();
  const candles = s.candles;
  const trade = s.trade;
  const traded = trade.entry !== undefined;
  const times = candles.map((c) => Date.parse(c[0]));
  const index = (ts?: string) => (ts ? Math.max(0, times.filter((t) => t <= Date.parse(ts)).length - 1) : -1);
  const first = index(s.first_candle);
  const second = index(s.second_candle);
  const entry = index(trade.entry_at);
  const exit = index(trade.exit_at);

  const prices = candles.flatMap((c) => [c[2], c[3]]).concat([s.range_high, s.range_low],
    traded ? [trade.entry!, trade.exit!] : []);
  // A target the price never came near would flatten the candles, so it is only named.
  const seen = Math.max(...prices) - Math.min(...prices) || 1;
  const targetFits = trade.target !== undefined && trade.target < Math.max(...prices) + seen * 0.6 && trade.target > Math.min(...prices) - seen * 0.6;
  if (targetFits) prices.push(trade.target!);
  const lo = Math.min(...prices);
  const hi = Math.max(...prices);
  const h = HEIGHT - PAD.top - PAD.bottom;
  const y = (v: number) => PAD.top + h - ((v - lo) / (hi - lo || 1)) * h;

  const long = trade.direction === "BUY" || s.direction === "BULLISH";
  const lines: { key: string; label: string; value: number; from: number }[] = [
    { key: "range", label: traded && !long ? "High, stop" : "Range high", value: s.range_high, from: first },
    { key: "range", label: traded && long ? "Low, stop" : "Range low", value: s.range_low, from: first },
    ...(traded ? [{ key: "entry", label: "Entry", value: trade.entry!, from: entry }, { key: "exit", label: "Exit", value: trade.exit!, from: exit }] : []),
    ...(targetFits ? [{ key: "target", label: "Target", value: trade.target!, from: entry }] : []),
  ];
  const labels = spread(lines.map((l) => y(l.value)));
  // Room for the longest label, so that index prices aren't cut off.
  const room = 18 + 6.4 * Math.max(...lines.map((l) => `${l.label} ${num(l.value)}`.length));
  const w = Math.max(60, width - PAD.left - room);
  const right = PAD.left + w;
  const step = w / Math.max(1, candles.length);
  const body = Math.max(1, Math.min(12, step * 0.68));
  const x = (i: number) => PAD.left + (i + 0.5) * step;
  const marks = [0, Math.floor((candles.length - 1) / 2), candles.length - 1].filter((v, i, all) => all.indexOf(v) === i);
  const shown = at === null ? null : candles[at];

  return (
    <ChartFrame title={`${s.symbol}, ${s.timeframe} candles`} note="Hollow candles closed higher, filled ones lower. The shaded pair made the range."
      head={["Candle", "Open", "High", "Low", "Close"]}
      rows={candles.map((c) => [dateTime(c[0]), num(c[1]), num(c[2]), num(c[3]), num(c[4])])}>
      <div className="plot" ref={ref}>
        <svg width={width} height={HEIGHT} role="img" aria-labelledby={id}
          onPointerMove={(e) => {
            const i = Math.floor((e.clientX - e.currentTarget.getBoundingClientRect().left - PAD.left) / step);
            setAt(i >= 0 && i < candles.length ? i : null);
          }} onPointerLeave={() => setAt(null)}>
          <title id={id}>{`Range ${num(s.range_low)} to ${num(s.range_high)}, confirmed ${clock(s.confirmed)}. ${traded
            ? `${long ? "Bought" : "Sold short"} at ${num(trade.entry)} (${clock(trade.entry_at)}), stop ${num(trade.stop)}, target ${num(trade.target)}, out at ${num(trade.exit)} (${clock(trade.exit_at)}).` : "No trade."}`}</title>
          <rect className="pair" x={PAD.left + first * step} width={(second - first + 1) * step} y={PAD.top} height={h} />
          {candles.map((c, i) => {
            const [, open, high, low, close] = c;
            return (
              <g key={c[0]} className={close >= open ? "candle up" : "candle down"}>
                <line x1={x(i)} x2={x(i)} y1={y(high)} y2={y(Math.max(open, close))} />
                <line x1={x(i)} x2={x(i)} y1={y(Math.min(open, close))} y2={y(low)} />
                <rect x={x(i) - body / 2} width={body} y={y(Math.max(open, close))} height={Math.max(1, Math.abs(y(open) - y(close)))} />
              </g>
            );
          })}
          {lines.map((l, i) => (
            <g key={l.label} className={`level ${l.key}`}>
              <line x1={PAD.left + Math.max(0, l.from) * step} x2={right} y1={y(l.value)} y2={y(l.value)} />
              <line className="leader" x1={right} x2={right + 8} y1={y(l.value)} y2={labels[i]} />
              <text x={right + 11} y={labels[i]} dy="0.32em">{l.label} {num(l.value)}</text>
            </g>
          ))}
          {traded && <path className="mark entry" d={long ? `M${x(entry)},${y(trade.entry!) + 3}l6,11h-12z` : `M${x(entry)},${y(trade.entry!) - 3}l6,-11h-12z`} />}
          {traded && <path className="mark exit" d={`M${x(exit) - 5},${y(trade.exit!) - 5}l10,10m0,-10l-10,10`} />}
          {marks.map((i) => (
            <text key={i} className="tick" x={x(i)} y={HEIGHT - 6} textAnchor={i === 0 ? "start" : i === candles.length - 1 ? "end" : "middle"}>{clock(candles[i][0])}</text>
          ))}
        </svg>
        {shown && at !== null && (
          <div className="tooltip" role="status" style={x(at) > width / 2 ? { right: width - x(at) + 10, top: PAD.top } : { left: x(at) + 10, top: PAD.top }}>
            <strong>{clock(shown[0])}</strong><span>Open {num(shown[1])}, close {num(shown[4])}</span><span>High {num(shown[2])}, low {num(shown[3])}</span>
          </div>
        )}
      </div>
    </ChartFrame>
  );
}

export function SetupView({ setup: s, facts = true }: { setup: SetupDetails; facts?: boolean }) {
  const t = s.trade;
  return (
    <>
      {s.candles.length > 0 && <SetupChart setup={s} />}
      <dl className="stats">
        <Stat label="Pair" value={words(s.pair)} hint={`${clock(s.first_candle)} and ${clock(s.second_candle)}`} />
        <Stat label="Known from" value={clock(s.confirmed)} hint={s.timeframe} />
        <Stat label="Range" value={num(s.range)} hint={`${num(s.range_low)} to ${num(s.range_high)}`} />
        <Stat label="Buy from" value={num(s.buy_above)} />
        {s.sell_below !== null && <Stat label="Sell from" value={num(s.sell_below)} />}
        {s.contract && <Stat label="Contract" value={s.contract} />}
        {facts && t.entry !== undefined && <>
          <Stat label={t.direction === "BUY" ? "Bought" : "Sold short"} value={num(t.entry)} hint={clock(t.entry_at)} />
          <Stat label="Stop" value={num(t.stop)} />
          <Stat label="Exit" value={num(t.exit)} hint={clock(t.exit_at)} />
        </>}
        {t.target !== undefined && <Stat label="Target" value={num(t.target)} />}
      </dl>
      <section><h3>What happened</h3>
        <ol className="plain">{s.events.map((e, i) => (
          <li key={i}>{clock(e.at, true)}: {outcomeText(e.event)}{e.price !== undefined && ` at ${num(e.price)}`}{e.reason && <span className="muted"> {reasonText(e.reason)}</span>}</li>
        ))}</ol>
      </section>
    </>
  );
}

const PAGE = 25;

/** Every recorded setup, traded or not. Shows nothing for strategies that don't record them. */
export function SetupsPanel({ run, strategy, points }: { run?: string; strategy?: string; points?: boolean }) {
  const [outcome, setOutcome] = useState("");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<Setup | null>(null);
  const query = useSetups({ run, strategy, outcome, limit: PAGE, offset });
  if (!query.data || (query.data.total === 0 && !outcome)) return null;
  return (
    <Panel title="Setups" note="Every setup that ended, with the reason. Choose one to see it on the chart."
      actions={<Select label="Outcome" value={outcome} any="All" onChange={(v) => { setOutcome(v); setOffset(0); }}
        options={["TARGET_HIT", "STOP_LOSS_HIT", "SESSION_EXIT", "ENTRY_REJECTED", "SETUP_REJECTED", "SETUP_EXPIRED", "SETUP_REPLACED"].map((o) => [o, outcomeText(o)])} />}>
      <Loaded query={query}>{(page) => page.items.length === 0 ? <Empty>No setup ended this way.</Empty> : (
        <>
          <div className="table-wrap" tabIndex={0} role="region" aria-label="Setups">
            <table>
              <thead><tr><th>Known from</th><th>Stock</th><th>Candles</th><th className="n">Low</th><th className="n">High</th><th>Outcome</th><th>Reason</th><th className="n">{points ? "Points" : "Gross P&L"}</th></tr></thead>
              <tbody>{page.items.map((s) => (
                <tr key={`${s.variant}-${s.token}-${s.setup_start}`}>
                  <td className="nowrap"><button className="link" onClick={() => setOpen(s)}>{dateTime(s.setup_start)}</button></td>
                  <td>{s.symbol}</td><td>{s.details.timeframe}, {words(s.details.pair).toLowerCase()}</td>
                  <td className="n">{num(s.details.range_low)}</td><td className="n">{num(s.details.range_high)}</td>
                  <td><Badge tone={TONE[s.outcome]}>{outcomeText(s.outcome)}</Badge></td>
                  <td>{s.outcome === "SESSION_EXIT" ? "" : s.reasons.map(reasonText).join(", ")}</td>
                  <td className={`n ${tone(s.details.trade.gross_pnl)}`}>{signed(s.details.trade.gross_pnl)}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {page.total > PAGE && (
            <nav className="pager" aria-label="Pages of setups">
              <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
              <span>{page.offset + 1}–{page.offset + page.items.length} of {plural(page.total, "setup")}</span>
              <button disabled={offset + PAGE >= page.total} onClick={() => setOffset(offset + PAGE)}>Next</button>
            </nav>
          )}
        </>
      )}</Loaded>
      {open && <SetupDrawer setup={open} points={points} onClose={() => setOpen(null)} />}
    </Panel>
  );
}

function SetupDrawer({ setup, points, onClose }: { setup: Setup; points?: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => ref.current?.showModal(), []);
  return (
    <dialog ref={ref} className="drawer" aria-label="Setup details" onClose={onClose}
      onClick={(e) => e.target === e.currentTarget && ref.current?.close()}>
      <div className="drawer-body"><div className="stack">
        <button className="drawer-close" onClick={() => ref.current?.close()}>Close</button>
        <header>
          <h2>{setup.symbol} {dateTime(setup.setup_start)}</h2>
          <p className="badges"><Badge tone={TONE[setup.outcome]}>{outcomeText(setup.outcome)}</Badge>
            {setup.details.trade.gross_pnl !== undefined && <span className={tone(setup.details.trade.gross_pnl)}>{points ? `${signed(setup.details.trade.gross_pnl)} points` : `${rupees(setup.details.trade.gross_pnl)} before charges`}</span>}</p>
        </header>
        <SetupView setup={setup.details} />
      </div></div>
    </dialog>
  );
}
