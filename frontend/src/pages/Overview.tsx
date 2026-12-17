import { useState } from "react";
import { useLive, usePerformance, useSession, useTrades } from "../api";
import { AlertList } from "../components/AlertList";
import { LineChart } from "../components/charts";
import { Tiles } from "../components/Results";
import { TradeDrawer, TradeTable } from "../components/Trades";
import { Badge, Empty, Loaded, Notice, Panel, SampleWarning, Stat } from "../components/ui";
import { dateTime, num, rupees, tone, words } from "../format";
import { href } from "../router";
import type { LiveState, Stock } from "../types";

export const StartHelp = () => (
  <Notice>
    The trading app isn't running, so there are no live prices, setups or positions. To start it, stop this dashboard and
    run <code>python -m algotrade run</code>. Past trades and replays work as usual.
  </Notice>
);

const stocksOf = (s: LiveState): [profile: string, stock: Stock][] =>
  Object.values(s.strategies ?? {}).flatMap((x) => (x.stocks ?? []).map((k): [string, Stock] => [x.profile, k]));

export function Overview() {
  const live = useLive();
  const mode = useSession().data?.mode;
  const [open, setOpen] = useState<string | null>(null);
  const kind = mode === "live" ? "live" : "paper";
  const filters = { mode: "REAL", run_mode: mode };
  const performance = usePerformance(filters, !!mode);
  const recent = useTrades({ ...filters, limit: 5 }, !!mode);
  return (
    <>
      <h1>Overview</h1>
      <Loaded query={live}>{(s) => (
        <>
          {s.trading ? <><Today state={s} /><Positions state={s} /><Setups state={s} /></> : <StartHelp />}
          <Panel title={`All ${kind} results`} note={kind === "paper" ? "Simulated fills on live prices. No money was involved." : undefined}
            actions={<a href={href("performance")}>Performance</a>}>
            {s.summary_real.trades === 0 ? <Empty>No closed {kind} trades yet.</Empty> : (
              <>
                <SampleWarning metrics={s.summary_real} />
                <Tiles metrics={s.summary_real} />
                {performance.data && (
                  <LineChart title="Running total after charges" note="In R: 1 R is the amount risked on a trade"
                    points={performance.data.curve.map((p) => ({ label: dateTime(p.exit_ts), value: p.total_r, detail: p.symbol }))} />
                )}
              </>
            )}
          </Panel>
          {!!recent.data?.items.length && (
            <Panel title="Latest trades" actions={<a href={href("trades")}>All trades</a>}>
              <TradeTable trades={recent.data.items} onOpen={setOpen} />
            </Panel>
          )}
          {s.trading && (
            <Panel title="Latest alerts" actions={<a href={href("alerts")}>All alerts</a>}>
              <AlertList alerts={s.alerts ?? []} limit={5} />
            </Panel>
          )}
        </>
      )}</Loaded>
      {open && <TradeDrawer id={open} onClose={() => setOpen(null)} />}
    </>
  );
}

const Today = ({ state: s }: { state: LiveState }) => (
  <Panel title="Today">
    <dl className="stats">
      <Stat label="Closed P&L" value={rupees(s.realized_net)} tone={tone(s.realized_net)} hint="after charges" />
      <Stat label="Open P&L" value={rupees(s.unrealized)} tone={tone(s.unrealized)} />
      <Stat label="Trades" value={s.trades_today ?? 0} />
      <Stat label="Open positions" value={s.open_positions?.length ?? 0} />
      <Stat label="Setups being watched" value={Object.values(s.strategies ?? {}).reduce((n, x) => n + (x.active_setups ?? 0), 0)} />
    </dl>
  </Panel>
);

function Positions({ state: s }: { state: LiveState }) {
  const stocks = stocksOf(s);
  const rows = s.open_positions ?? [];
  return (
    <Panel title="Open positions">
      {rows.length === 0 ? <Empty>None.</Empty> : (
        <div className="table-wrap" tabIndex={0} role="region" aria-label="Open positions">
          <table>
            <thead><tr><th>Stock</th><th className="n">Qty</th><th className="n">Entry</th><th className="n">Last price</th><th className="n">Stop</th><th>State</th></tr></thead>
            <tbody>{rows.map(([pid, symbol, qty, state]) => {
              const stock = stocks.find(([, k]) => k.symbol === symbol && k.position)?.[1];
              return (
                <tr key={pid}><td>{symbol}</td><td className="n">{qty}</td><td className="n">{num(stock?.position?.entry_price)}</td>
                  <td className="n">{num(stock?.ltp)}</td><td className="n">{num(stock?.position?.stop)}</td><td><Badge>{words(state)}</Badge></td></tr>
              );
            })}</tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

function Setups({ state: s }: { state: LiveState }) {
  const rows = stocksOf(s).filter(([, k]) => k.setup);
  return (
    <Panel title="Setups being watched" note="Waiting for the price to pass the trigger" actions={<a href={href("live")}>All stocks</a>}>
      {rows.length === 0 ? <Empty>None right now.</Empty> : (
        <div className="table-wrap" tabIndex={0} role="region" aria-label="Setups being watched">
          <table>
            <thead><tr><th>Stock</th><th>Profile</th><th>Candle</th><th className="n">Last price</th><th className="n">Trigger</th><th className="n">To trigger</th><th className="n">Stop</th></tr></thead>
            <tbody>{rows.map(([profile, k]) => (
              <tr key={`${profile} ${k.token}`}><td>{k.symbol}</td><td>{words(profile)}</td><td>{k.setup!.candle}</td><td className="n">{num(k.ltp)}</td>
                <td className="n">{num(k.setup!.trigger)}</td><td className="n">{num(k.setup!.distance === null ? null : -k.setup!.distance)}</td>
                <td className="n">{num(k.setup!.stop)}</td></tr>
            ))}</tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}
