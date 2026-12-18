import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { num, r, signed } from "../format";
import { Empty } from "./ui";

export function useWidth(): [React.RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => el.clientWidth && setWidth(el.clientWidth);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

/** Round axis steps covering [low, high] and zero. */
export function ticks(low: number, high: number, count = 4): number[] {
  const lo = Math.min(low, 0);
  const hi = Math.max(high, 0);
  const raw = (hi - lo || 1) / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= raw)!;
  const out: number[] = [];
  for (let i = Math.floor(lo / step + 1e-9); i <= Math.ceil(hi / step - 1e-9); i++) out.push(Number((i * step).toPrecision(12)));
  return out.length > 1 ? out : [0, step];
}

interface FrameProps {
  title: string;
  note?: string;
  head: string[];
  rows: (string | number)[][];
  children: ReactNode;
}

/** Every chart can be switched to the table behind it. */
export function ChartFrame({ title, note, head, rows, children }: FrameProps) {
  const [table, setTable] = useState(false);
  return (
    <figure className="chart">
      <figcaption>
        <div>
          <h3>{title}</h3>
          {note && <p className="note">{note}</p>}
        </div>
        {rows.length > 0 && (
          <button className="quiet" aria-pressed={table} onClick={() => setTable(!table)}>{table ? "Chart" : "Table"}</button>
        )}
      </figcaption>
      {rows.length === 0 ? <Empty>No closed trades to plot.</Empty> : table ? (
        <div className="table-wrap tall" tabIndex={0} role="region" aria-label={`${title}, table`}>
          <table>
            <thead><tr>{head.map((h, i) => <th key={h} className={i ? "n" : ""}>{h}</th>)}</tr></thead>
            <tbody>{rows.map((row, i) => <tr key={i}>{row.map((c, j) => <td key={j} className={j ? "n" : ""}>{c}</td>)}</tr>)}</tbody>
          </table>
        </div>
      ) : children}
    </figure>
  );
}

export interface LinePoint {
  label: string;
  value: number;
  detail?: string;
}

const PAD = { left: 44, right: 64, top: 12, bottom: 24 };

/** One series over consecutive trades, in R. Starts from zero before the first trade. */
export function LineChart({ title, note, points, height = 220 }: { title: string; note?: string; points: LinePoint[]; height?: number }) {
  const [ref, width] = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const id = useId();
  const values = [0, ...points.map((p) => p.value)];
  const ys = ticks(Math.min(...values), Math.max(...values));
  const w = Math.max(40, width - PAD.left - PAD.right);
  const h = height - PAD.top - PAD.bottom;
  const x = (i: number) => PAD.left + (points.length ? (i / points.length) * w : 0);
  const y = (v: number) => PAD.top + h - ((v - ys[0]) / (ys[ys.length - 1] - ys[0])) * h;
  const path = values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  const last = points.length;
  const clampTo = (i: number) => Math.min(last, Math.max(1, i));
  const move = (e: PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    setAt(clampTo(Math.round(((e.clientX - box.left - PAD.left) / w) * last)));
  };
  const keys = (e: KeyboardEvent) => {
    const step = { ArrowLeft: -1, ArrowRight: 1, Home: -Infinity, End: Infinity }[e.key];
    if (step === undefined) return;
    e.preventDefault();
    setAt(clampTo((at ?? last) + step));
  };
  const shown = at === null ? null : points[clampTo(at) - 1];
  const xTicks = [...new Set(w < 280 ? [1, last] : [1, Math.round((last + 1) / 2), last])].filter((i) => i >= 1);

  return (
    <ChartFrame title={title} note={note} head={["Trade closed", "Value (R)", "Trade"]}
      rows={points.map((p) => [p.label, signed(p.value), p.detail ?? ""])}>
      <div className="plot" ref={ref}>
        <svg width={width} height={height} role="img" tabIndex={0} aria-labelledby={id} onPointerMove={move}
          onPointerLeave={() => setAt(null)} onFocus={() => setAt(at ?? last)} onBlur={() => setAt(null)} onKeyDown={keys}>
          <title id={id}>{`${title}: ${r(values[last])} after ${last} trades`}</title>
          {ys.map((v) => (
            <g key={v}>
              <line className={v === 0 ? "axis" : "grid"} x1={PAD.left} x2={PAD.left + w} y1={y(v)} y2={y(v)} />
              <text className="tick" x={PAD.left - 8} y={y(v)} dy="0.32em" textAnchor="end">{num(v, ys[1] - ys[0] < 1 ? 1 : 0)}</text>
            </g>
          ))}
          {xTicks.map((i) => (
            <text key={i} className="tick" x={x(i)} y={height - 6}
              textAnchor={i === last && last > 1 ? "end" : "middle"}>{points[i - 1].label.slice(0, 10)}</text>
          ))}
          <path className="line" d={path} />
          <circle className="dot" cx={x(last)} cy={y(values[last])} r={4} />
          <text className="end-label" x={x(last) + 8} y={y(values[last])} dy="0.32em">{r(values[last])}</text>
          {shown && at !== null && (
            <>
              <line className="crosshair" x1={x(at)} x2={x(at)} y1={PAD.top} y2={PAD.top + h} />
              <circle className="dot" cx={x(at)} cy={y(shown.value)} r={5} />
            </>
          )}
        </svg>
        {shown && at !== null && (
          <div className="tooltip" role="status" style={x(at) > width / 2 ? { right: width - x(at) + 10, top: PAD.top } : { left: x(at) + 10, top: PAD.top }}>
            <strong>{r(shown.value)}</strong>
            <span>{shown.label}</span>
            {shown.detail && <span>{shown.detail}</span>}
          </div>
        )}
      </div>
    </ChartFrame>
  );
}

export interface BarRow {
  label: string;
  hint?: string;
  value: number;
  trades: number;
}

/** Horizontal bars either side of zero. Rows keep the order given, so a filter never reshuffles them. */
export function BarChart({ title, note, rows, unit }: { title: string; note?: string; rows: BarRow[]; unit: string }) {
  const lo = Math.min(0, ...rows.map((b) => b.value));
  const hi = Math.max(0, ...rows.map((b) => b.value));
  const span = hi - lo || 1;
  const zero = (-lo / span) * 100;
  return (
    <ChartFrame title={title} note={note} head={["Group", unit, "Trades"]}
      rows={rows.map((b) => [b.hint ? `${b.label} · ${b.hint}` : b.label, signed(b.value), b.trades])}>
      <ul className="bars">
        {rows.map((b) => {
          const size = (Math.abs(b.value) / span) * 100;
          const text = `${b.hint ?? b.label}: ${r(b.value)}, ${b.trades} ${b.trades === 1 ? "trade" : "trades"}`;
          return (
            <li key={b.label} tabIndex={0} aria-label={text}>
              <span className="bar-name">{b.label}</span>
              <span className="bar-track">
                <i className="zero" style={{ left: `${zero}%` }} />
                <i className={b.value < 0 ? "bar neg" : "bar pos"}
                  style={{ left: `${b.value < 0 ? zero - size : zero}%`, width: `${size}%` }} />
              </span>
              <span className="bar-value">{signed(b.value)}</span>
              <span className="tooltip" aria-hidden="true"><strong>{r(b.value)}</strong><span>{b.hint ?? b.label}</span>
                <span>{b.trades} {b.trades === 1 ? "trade" : "trades"}</span></span>
            </li>
          );
        })}
      </ul>
    </ChartFrame>
  );
}

const EDGE = 5;

/** Trades counted in 1 R wide bins; everything beyond ±5 R goes in the end bins. */
export function bins(values: number[]): { label: string; from: number; count: number }[] {
  const out = [];
  for (let from = -EDGE - 1; from <= EDGE; from++) {
    const label = from < -EDGE ? `Below −${EDGE} R` : from === EDGE ? `${EDGE} R or more` : `${num(from, 0)} to ${num(from + 1, 0)} R`;
    const count = values.filter((v) => Math.max(-EDGE - 1, Math.min(EDGE, Math.floor(v))) === from).length;
    out.push({ label, from, count });
  }
  return out;
}

export function Histogram({ title, note, values }: { title: string; note?: string; values: number[] }) {
  const data = bins(values);
  const top = Math.max(1, ...data.map((b) => b.count));
  return (
    <ChartFrame title={title} note={note} head={["Net result", "Trades"]} rows={values.length ? data.map((b) => [b.label, b.count]) : []}>
      <ul className="columns">
        {data.map((b) => (
          <li key={b.from} tabIndex={0} aria-label={`${b.label}: ${b.count}`}>
            <span className="column-value">{b.count === top ? b.count : ""}</span>
            <i className={b.from < 0 ? "neg" : "pos"} style={{ height: `${(b.count / top) * 130}px` }} />
            <span className="column-name">{b.from < -EDGE ? `<−${EDGE}` : b.from === EDGE ? `${EDGE}+` : num(b.from, 0)}</span>
            <span className="tooltip" aria-hidden="true"><strong>{b.count}</strong><span>{b.label}</span></span>
          </li>
        ))}
      </ul>
    </ChartFrame>
  );
}
