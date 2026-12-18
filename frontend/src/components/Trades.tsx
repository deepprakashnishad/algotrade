import { useEffect, useRef } from "react";
import { useConfig, useTrade } from "../api";
import { clock, dateTime, duration, num, r, rupees, signed, tone, words } from "../format";
import { condition, FILTER, filterPassed, isHypothetical, strategyName, timeframe } from "../labels";
import type { Trade, TradeDetail } from "../types";
import { SetupView } from "./Setups";
import { Badge, Check, Loaded, ModeBadge, Notice, Stat } from "./ui";

const COLUMNS: [key: string, title: string, numeric?: boolean][] = [
  ["exit_ts", "Closed"], ["symbol", "Stock"], ["variant", "Variant"], ["mode", "Kind"],
  ["qty", "Qty", true], ["entry_price", "Entry", true], ["exit_price", "Exit", true],
  ["net_r", "Net R", true], ["net_pnl", "Net P&L", true], ["exit_reason", "Exit reason"],
];

export function TradeTable({ trades, sort, order, onSort, onOpen }: {
  trades: Trade[]; sort?: string; order?: string; onSort?: (key: string, order: string) => void; onOpen: (id: string) => void;
}) {
  const config = useConfig().data;
  const several = (config?.strategies.length ?? 0) > 1 || new Set(trades.map((t) => t.strategy_id)).size > 1;
  return (
    <div className="table-wrap" tabIndex={0} role="region" aria-label="Trades">
      <table>
        <thead>
          <tr>
            {COLUMNS.map(([key, title, numeric]) => (
              <th key={key} className={numeric ? "n" : ""}
                aria-sort={sort === key ? (order === "asc" ? "ascending" : "descending") : undefined}>
                {onSort ? (
                  <button className="sort" onClick={() => onSort(key, sort === key && order === "desc" ? "asc" : "desc")}>
                    {title}<span aria-hidden="true">{sort === key ? (order === "asc" ? " ↑" : " ↓") : ""}</span>
                  </button>
                ) : title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {trades.map((t) => (
            <tr key={t.trade_id}>
              <td className="nowrap">{dateTime(t.exit_ts)}</td>
              <td><button className="link" onClick={() => onOpen(t.trade_id)}>{t.symbol}</button></td>
              <td>{several && t.strategy_id ? `${strategyName(t.strategy_id, config)} · ` : ""}{t.variant}</td>
              <td><ModeBadge trade={t} /></td>
              <td className="n">{t.qty}</td>
              <td className="n">{num(t.entry_price)}</td>
              <td className="n">{num(t.exit_price)}</td>
              <td className={`n ${tone(t.net_r)}`}>{signed(t.net_r)}</td>
              <td className={`n ${tone(t.net_pnl)}`}>{rupees(t.net_pnl)}</td>
              <td className="nowrap">{words(t.exit_reason)}{t.ambiguous ? " *" : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function TradeDrawer({ id, run, onClose }: { id: string; run?: string; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => ref.current?.showModal(), []);
  const trade = useTrade(id, run);
  return (
    <dialog ref={ref} className="drawer" aria-label="Trade details" onClose={onClose}
      onClick={(e) => e.target === e.currentTarget && ref.current?.close()}>
      <div className="drawer-body">
        <button className="drawer-close" onClick={() => ref.current?.close()}>Close</button>
        <Loaded query={trade}>{(t) => <Detail trade={t} />}</Loaded>
      </div>
    </dialog>
  );
}

const show = (v: unknown): string =>
  v === null || v === undefined ? "–"
    : typeof v === "number" ? num(v)
    : typeof v === "boolean" ? (v ? "yes" : "no")
    : Array.isArray(v) ? v.map(show).join(", ")
    : typeof v === "object" ? Object.entries(v).map(([k, x]) => `${words(k).toLowerCase()} ${show(x)}`).join(", ")
    : String(v);

function Detail({ trade: t }: { trade: TradeDetail }) {
  const d = t.details ?? {};
  const config = useConfig().data;
  const tf = d.timeframes;
  const indicators = Object.entries<any[]>(d.indicators ?? {}).map(([role, list]) => [role, list?.[list.length - 1]] as const).filter(([, s]) => s);
  const filters = Object.entries<any>(d.filters ?? {});
  const conditions = Object.entries<boolean>(d.mandatory ?? {});
  const stops: any[] = d.stop_history ?? [];
  const profile = t.profile || d.profile;
  return (
    <>
      <header>
        <h2>{t.symbol} <span className={tone(t.net_r)}>{r(t.net_r)}</span></h2>
        <p className="badges"><ModeBadge trade={t} />{t.strategy_id && <Badge>{strategyName(t.strategy_id, config)}</Badge>}<Badge>{t.variant}</Badge>{t.direction === "SELL" && <Badge>Short</Badge>}{profile && <Badge>{words(profile)}</Badge>}</p>
      </header>
      {d.reason && <p>{String(d.reason)}</p>}
      {isHypothetical(t) && <Notice>Hypothetical trade. No order was placed.</Notice>}
      {!!t.ambiguous && (
        <Notice tone="warning">One candle touched both the stop and a target, and the data can't show which came first. It is counted against the trade.</Notice>
      )}
      <dl className="stats">
        <Stat label="Net P&L" value={rupees(t.net_pnl)} tone={tone(t.net_pnl)} hint={`${rupees(t.gross_pnl)} before ₹${num(t.charges)} charges`} />
        <Stat label="Entry" value={num(t.entry_price)} hint={`${dateTime(t.entry_ts)}${t.entry_session ? `, ${t.entry_session}` : ""}`} />
        <Stat label="Exit" value={num(t.exit_price)} hint={`${dateTime(t.exit_ts)}${t.exit_session ? `, ${t.exit_session}` : ""}`} />
        <Stat label="Quantity" value={t.qty} />
        <Stat label="First stop" value={num(t.initial_stop)} hint={t.initial_risk === null ? undefined : `risk ₹${num(t.initial_risk)} a share`} />
        <Stat label="Last stop" value={num(t.final_stop)} />
        <Stat label="Best point" value={r(t.mfe_r)} />
        <Stat label="Worst point" value={r(t.mae_r)} />
        <Stat label="Held for" value={duration(t.duration_s)} />
        <Stat label="Exit reason" value={words(t.exit_reason)} />
        <Stat label="Entry slippage" value={num(t.entry_slippage)} hint={`exit ${num(t.exit_slippage)}`} />
      </dl>

      {t.setup && <SetupView setup={t.setup.details} facts={false} />}

      {conditions.length > 0 && (
        <section><h3>Conditions at entry</h3>
          <ul className="checks">{conditions.map(([k, ok]) => <li key={k}><Check ok={ok} /> <span>{condition(k, tf)}</span></li>)}</ul>
        </section>
      )}

      {indicators.length > 0 && (
        <section><h3>Indicators at entry</h3>
          <div className="table-wrap" tabIndex={0} role="region" aria-label="Indicators at entry">
            <table>
              <thead><tr><th>Timeframe</th>{["Close", "SMA 20", "SMA 200", "ADX", "+DI", "−DI", "ATR", "VWAP"].map((h) => <th key={h} className="n">{h}</th>)}</tr></thead>
              <tbody>{indicators.map(([role, s]) => (
                <tr key={role}><td>{timeframe(role, tf)}</td>
                  {[s.close, s.sma20, s.sma200, s.adx, s.plus_di, s.minus_di, s.atr, s.vwap].map((x, i) => <td key={i} className="n">{num(x)}</td>)}</tr>
              ))}</tbody>
            </table>
          </div>
        </section>
      )}

      {filters.length > 0 && (
        <section><h3>Optional filters at entry</h3>
          <p className="note">Recorded for every trade. Only a variant that uses a filter acts on it.</p>
          <ul className="checks wide">{filters.map(([k, f]) => {
            const { passed: _passed, ...values } = typeof f === "object" && f ? f : {};
            return (
              <li key={k}><Check ok={filterPassed(f)} /> <span>{k}. {FILTER[k] ?? k}
                {Object.keys(values).length > 0 && <small>{show(values)}</small>}</span></li>
            );
          })}</ul>
        </section>
      )}

      {stops.length > 0 && (
        <section><h3>Stop changes</h3>
          <ol className="plain">{stops.map((s, i) => Array.isArray(s)
            ? <li key={i}>{clock(String(s[0]), true)}: {show(s[1])} → {show(s[2])} <span className="muted">{words(String(s[3] ?? ""))}</span></li>
            : <li key={i}>{show(s)}</li>)}</ol>
        </section>
      )}
    </>
  );
}
