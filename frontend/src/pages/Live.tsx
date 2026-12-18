import { useQueryClient } from "@tanstack/react-query";
import { Fragment, useState, type FormEvent } from "react";
import { post, useConfig, useLive, useSession } from "../api";
import { PositionTable, runName } from "../components/Positions";
import { outcomeText, SetupsPanel } from "../components/Setups";
import { Badge, Check, Empty, Loaded, Notice, Panel, Stat, useConfirm, type Tone } from "../components/ui";
import { clock, dateTime, day, num, r, words } from "../format";
import { condition, FILTER, filterPassed, PHASE, plain, plural, STATUS, tfText } from "../labels";
import { navigate } from "../router";
import type { LiveState, Stock, StrategyState, Watched } from "../types";
import { StartHelp } from "./Overview";

const PHASE_TONE: Record<string, Tone> = { SETUP: "info", ENTRY_PENDING: "warning", IN_TRADE: "good" };

export function Live({ params }: { params: Record<string, string> }) {
  return (
    <>
      <h1>Live</h1>
      <Loaded query={useLive()}>{(s) => (s.trading ? <Strategies state={s} chosen={params.strategy} /> : <StartHelp />)}</Loaded>
    </>
  );
}

function Strategies({ state, chosen }: { state: LiveState; chosen?: string }) {
  const all = Object.entries(state.strategies ?? {});
  const [name, strategy] = all.find(([n]) => n === chosen) ?? all[0] ?? [];
  const oneStrategy = new Set(all.map(([n]) => n.split(":")[0])).size === 1;
  if (!name || !strategy) return <Empty>The app is still starting.</Empty>;
  return (
    <>
      {all.length > 1 && (
        <div className="tabs" role="group" aria-label="Strategy and profile">
          {all.map(([n, s]) => (
            <button key={n} aria-pressed={n === name} onClick={() => navigate("live", { strategy: n }, true)}>
              {s.profile && oneStrategy && all.filter(([, x]) => x.profile === s.profile).length === 1 ? words(s.profile) : runName(n)}</button>
          ))}
        </div>
      )}
      {strategy.error ? <Notice tone="critical">This strategy failed to report: {strategy.error}</Notice>
        : strategy.watched ? <WatchedStocks key={name} name={name} state={state} strategy={strategy} />
        : <Stocks key={name} state={state} strategy={strategy} shared={all.length > 1} />}
    </>
  );
}

const SETUP_STATE: Record<string, string> = {
  SEARCHING: "Looking for a pair", SETUP_IDENTIFIED: "Setup found", WAITING_FOR_BREAKOUT: "Waiting for the break", POSITION_OPEN: "In a trade",
  POSITION_CLOSED: "Trade closed", DAILY_LOCKED: "Done for today",
};
const SETUP_TONE: Record<string, Tone> = { WAITING_FOR_BREAKOUT: "info", POSITION_OPEN: "good", DAILY_LOCKED: "warning" };

function SetupNow({ setup: s }: { setup: NonNullable<Watched["setup"]> }) {
  const c = s.current;
  const text = s.locked ? words(s.locked)
    : c ? `${c.symbol} ${c.timeframe}: ${num(c.range_low)} to ${num(c.range_high)}${s.state === "WAITING_FOR_BREAKOUT" ? `, buy from ${num(c.buy_above)}${c.sell_below === null ? "" : `, sell from ${num(c.sell_below)}`}` : ""}`
    : s.contract ? `Signal given, watching ${s.contract}` : `${s.timeframe} candles`;
  return <>{text}{s.last && <small className="muted"> Last: {outcomeText(s.last.outcome).toLowerCase()}{s.last.reason && s.last.outcome !== "SESSION_EXIT" ? ` (${/^[A-Z0-9_]+$/.test(s.last.reason) ? words(s.last.reason).toLowerCase() : s.last.reason})` : ""} {clock(s.last.at)}</small>}</>;
}

/** A strategy without its own per-stock report: prices, candles and its positions. */
function WatchedStocks({ name, state, strategy }: { name: string; state: LiveState; strategy: StrategyState }) {
  const [find, setFind] = useState("");
  const roles = (["TREND", "PULLBACK", "EXECUTION"] as const).filter((x) => strategy.timeframes[x]);
  const stocks = strategy.watched!.filter((s) => s.symbol.includes(find.trim().toUpperCase()));
  const positions = (state.positions ?? []).filter((p) => p.strategy === name);
  const setups = strategy.watched!.some((s) => s.setup);
  return (
    <>
      {positions.length > 0 && <Panel title="Open positions" note="P&L counts from the entry, after estimated charges"><PositionTable positions={positions} /></Panel>}
      <Panel title={`${runName(name)}: ${plural(strategy.monitored, "stock")}`} note={tfText(strategy.timeframes)}
        actions={<input type="search" aria-label="Find a stock" placeholder="Find a stock" value={find} onChange={(e) => setFind(e.target.value)} />}>
        {stocks.length === 0 ? <Empty>{find ? "No stock matches." : "No stocks on the watchlist."}</Empty> : (
          <div className="table-wrap" tabIndex={0} role="region" aria-label="Stocks">
            <table>
              <thead><tr><th>Stock</th><th className="n">Last price</th><th>State</th>
                {setups && <><th>Setup</th><th className="n">Trades today</th></>}
                {roles.map((x) => <th key={x} className="n">Last {strategy.timeframes[x]} candle</th>)}</tr></thead>
              <tbody>{stocks.map((k) => {
                const waiting = roles.map((x) => k.candles[x]).find((c) => c && c.count < c.need);
                return (
                  <tr key={k.token}><td>{k.symbol}</td><td className="n">{num(k.ltp)}</td>
                    <td>{k.in_position ? <Badge tone="good">In a trade</Badge>
                      : waiting ? <Badge>Warming up: {waiting.count} of {plural(waiting.need, "candle")}</Badge> : k.setup ? <Badge tone={SETUP_TONE[k.setup.state]}>{SETUP_STATE[k.setup.state] ?? words(k.setup.state)}</Badge> : <Badge>Watching</Badge>}</td>
                    {setups && <><td>{k.setup && <SetupNow setup={k.setup} />}</td>
                      <td className="n">{k.setup && `${k.setup.trades_today}${k.setup.max_trades ? ` of ${k.setup.max_trades}` : ""}`}</td></>}
                    {roles.map((x) => {
                      const c = k.candles[x];
                      return <td key={x} className="n">{num(c?.close)}{c?.start && <small className="muted"> {/[dwM]$/.test(strategy.timeframes[x]!) ? day(c.start) : dateTime(c.start).slice(5)}</small>}</td>;
                    })}</tr>
                );
              })}</tbody>
            </table>
          </div>
        )}
        <p className="note">The time is the candle's start. Trading on or off per stock is only available for MTF ADX; for this strategy, change <code>symbols</code> in <code>config.toml</code>.</p>
      </Panel>
      {setups && <SetupsPanel strategy={name} />}
    </>
  );
}

function Stocks({ state, strategy, shared }: { state: LiveState; strategy: StrategyState; shared: boolean }) {
  const [open, setOpen] = useState<number | null>(null);
  const [find, setFind] = useState("");
  const tf = strategy.timeframes;
  const stocks = strategy.stocks.filter((s) => s.symbol.includes(find.trim().toUpperCase()));
  const shadow = Object.entries(strategy.shadow ?? {}).filter(([, v]) => v.open || v.setups);
  return (
    <>
      <Panel title={`${words(strategy.profile)}: ${plural(strategy.monitored, "stock")}`} note={tfText(tf)}
        actions={<>
          <input type="search" aria-label="Find a stock" placeholder="Find a stock" value={find} onChange={(e) => setFind(e.target.value)} />
          <AddStock />
        </>}>
        {shared && <p className="note">Trading on or off, quantity and the trade limit are shared by all profiles.</p>}
        <div className="table-wrap" tabIndex={0} role="region" aria-label="Stocks">
          <table>
            <thead><tr><th>Stock</th><th className="n">Last price</th><th>State</th><th>{tf.TREND} trend</th><th>{tf.EXECUTION} trend</th>
              <th className="n">{tf.EXECUTION} ADX</th><th>Conditions</th><th>Trading</th><th className="n">Trades used</th></tr></thead>
            <tbody>{stocks.map((k) => {
              const total = Object.keys(k.conditions).length;
              const shown = open === k.token;
              return (
                <Fragment key={k.token}>
                  <tr className={shown ? "open" : ""}>
                    <td><button className="link" aria-expanded={shown} onClick={() => setOpen(shown ? null : k.token)}>
                      <span aria-hidden="true">{shown ? "▾ " : "▸ "}</span>{k.symbol}</button></td>
                    <td className="n">{num(k.ltp)}</td>
                    <td>{k.degraded ? <Badge tone="warning">No data</Badge> : !k.ready ? <Badge>Warming up</Badge>
                      : <Badge tone={PHASE_TONE[k.phase]}>{PHASE[k.phase] ?? words(k.phase)}</Badge>}</td>
                    <td><Check ok={k.bias_15m?.bullish} /></td>
                    <td><Check ok={k.trend_2m && k.trend_2m.above && k.trend_2m.rising} /></td>
                    <td className="n">{num(k.momentum_2m?.adx, 1)}</td>
                    <td className="nowrap">{total ? `${total - k.failed.length} of ${total} met` : "–"}</td>
                    <td>{k.progress ? <Trading stock={k} /> : "–"}</td>
                    <td className="n">{k.progress ? `${k.progress.completed}/${k.progress.trade_limit}` : "–"}</td>
                  </tr>
                  {shown && <tr className="detail"><td colSpan={9}><StockDetail stock={k} strategy={strategy} state={state} /></td></tr>}
                </Fragment>
              );
            })}</tbody>
          </table>
        </div>
        {stocks.length === 0 && <Empty>{find ? "No stock matches." : "No stocks on the watchlist."}</Empty>}
      </Panel>
      {shadow.length > 0 && (
        <Panel title="Shadow variants active now" note="Hypothetical. They never place orders.">
          <div className="table-wrap" tabIndex={0} role="region" aria-label="Shadow variants"><table>
            <thead><tr><th>Variant</th><th>Description</th><th className="n">In a trade</th><th className="n">Setups</th></tr></thead>
            <tbody>{shadow.map(([id, v]) => <tr key={id}><td>{id}</td><td>{v.description}</td><td className="n">{v.open}</td><td className="n">{v.setups}</td></tr>)}</tbody>
          </table></div>
        </Panel>
      )}
    </>
  );
}

function Trading({ stock }: { stock: Stock }) {
  const p = stock.progress!;
  const tone: Tone = p.status === "REVIEW_PENDING" ? "warning" : p.enabled ? "good" : "neutral";
  return <Badge tone={tone}>{!p.enabled ? "Off" : p.status === "REVIEW_PENDING" ? STATUS.REVIEW_PENDING : "On"}</Badge>;
}

function StockDetail({ stock: k, strategy, state }: { stock: Stock; strategy: StrategyState; state: LiveState }) {
  const tf = strategy.timeframes;
  const conditions = Object.entries(k.conditions);
  const filters = Object.entries(k.filters);
  const results = state.stock_metrics[k.symbol];
  return (
    <div className="stock-detail">
      {k.degraded && <Notice tone="warning">{k.degraded}</Notice>}
      <div className="columns-3">
        <section><h3>Entry conditions</h3>
          {conditions.length === 0 ? <Empty>Not checked yet.</Empty>
            : <ul className="checks">{conditions.map(([c, ok]) => <li key={c}><Check ok={ok} /> <span>{condition(c, tf)}</span></li>)}</ul>}
        </section>
        <section><h3>Prices</h3>
          <dl className="settings">
            {k.setup && <><div><dt>Setup candle</dt><dd>{k.setup.candle}</dd></div>
              <div><dt>Trigger</dt><dd>{num(k.setup.trigger)}</dd></div><div><dt>Setup stop</dt><dd>{num(k.setup.stop)}</dd></div></>}
            {k.position && <><div><dt>Position</dt><dd>{k.position.qty} at {num(k.position.entry_price)}</dd></div>
              <div><dt>Stop</dt><dd>{num(k.position.stop)}</dd></div><div><dt>Target</dt><dd>{num(k.position.target)}</dd></div></>}
            <div><dt>{tf.EXECUTION} SMA 20</dt><dd>{num(k.trend_2m?.sma20)}</dd></div>
            <div><dt>{tf.EXECUTION} SMA 200</dt><dd>{num(k.trend_2m?.sma200)}</dd></div>
            <div><dt>{tf.EXECUTION} +DI / −DI</dt><dd>{num(k.momentum_2m?.pdi, 1)} / {num(k.momentum_2m?.mdi, 1)}</dd></div>
            <div><dt>{tf.PULLBACK} ADX</dt><dd>{num(k.adx_5m?.adx, 1)}{k.adx_5m && (k.adx_5m.rising ? ", rising" : ", not rising")}</dd></div>
            <div><dt>{tf.TREND} ADX</dt><dd>{num(k.bias_15m?.adx, 1)}</dd></div>
          </dl>
        </section>
        <section><h3>Trading</h3>
          {k.progress ? <Controls stock={k} /> : <Empty>Not available.</Empty>}
          {results && results.trades > 0 && (
            <dl className="stats small">
              <Stat label="Closed trades" value={results.trades} />
              <Stat label="Average" value={r(results.expectancy_net_r)} hint={results.sample_warning ? "too few to judge" : undefined} />
            </dl>
          )}
        </section>
      </div>
      {filters.length > 0 && (
        <section><h3>Optional filters at the last trigger</h3>
          <ul className="checks inline">{filters.map(([f, v]) => <li key={f}><Check ok={filterPassed(v)} /> <span>{f}. {FILTER[f] ?? f}</span></li>)}</ul>
        </section>
      )}
    </div>
  );
}

function useCommand() {
  const client = useQueryClient();
  return async (path: string, body?: object) => {
    const result = await post(path, body);
    await Promise.all([client.invalidateQueries({ queryKey: ["state"] }), client.invalidateQueries({ queryKey: ["config"] })]);
    return result;
  };
}

function Controls({ stock: k }: { stock: Stock }) {
  const confirm = useConfirm();
  const command = useCommand();
  const config = useConfig().data;
  const live = useSession().data?.mode === "live";
  const p = k.progress!;
  const max = config?.strategy.max_test_quantity ?? 1;
  const [quantity, setQuantity] = useState(String(p.quantity));
  const q = Number(quantity);
  const valid = Number.isInteger(q) && q >= 1 && q <= max;
  const at = `/api/stock/${k.token}`;
  const orders = live ? <strong>real orders with your money</strong> : "paper orders (no money involved)";

  const turnOn = () => confirm({
    title: `Turn on trading for ${k.symbol}?`, action: "Turn on", danger: live, done: `Trading is on for ${k.symbol}`,
    body: <p>When a setup triggers, the strategy will place {orders} for {plural(p.quantity, "share")}.</p>,
    run: () => command(`${at}/enable`),
  });
  const turnOff = () => confirm({
    title: `Turn off trading for ${k.symbol}?`, action: "Turn off", done: `Trading is off for ${k.symbol}`,
    body: <p>No new trades will start. An open position stays open and keeps its stop.</p>,
    run: () => command(`${at}/disable`),
  });
  const approve = () => confirm({
    title: `Allow more trades in ${k.symbol}?`, action: "Allow more", danger: live, done: `${k.symbol} may trade again`,
    body: <p>{k.symbol} has finished {p.completed} test trades and waits for your review. This allows {config?.strategy.approve_increment ?? "more"} more, as {orders}.</p>,
    run: () => command(`${at}/approve`),
  });
  const resize = (e: FormEvent) => {
    e.preventDefault();
    if (!valid || q === p.quantity) return;
    confirm({
      title: `Change the quantity for ${k.symbol}?`, action: "Change", danger: live && q > p.quantity, done: `${k.symbol} now trades ${plural(q, "share")}`,
      body: <p>From {p.quantity} to {plural(q, "share")} per trade, starting with the next one.</p>,
      run: () => command(`${at}/set_quantity`, { quantity: q }),
    });
  };
  const remove = () => confirm({
    title: `Remove ${k.symbol} from the watchlist?`, action: "Remove", danger: true, done: `${k.symbol} removed`,
    body: <p>The app stops watching it. Past trades stay. Refused while a position is open.</p>,
    run: () => command("/api/watchlist/remove", { symbol: k.symbol }),
  });

  return (
    <>
      <p>{p.enabled ? `On. ${STATUS[p.status] ?? words(p.status)}` : "Off"}, {p.completed} of {p.trade_limit} test trades used.</p>
      <div className="button-row">
        {p.enabled ? <button onClick={turnOff}>Turn off</button> : <button className="primary" onClick={turnOn}>Turn on</button>}
        {p.status === "REVIEW_PENDING" && <button className="primary" onClick={approve}>Allow more trades</button>}
        <button className="quiet" onClick={remove}>Remove</button>
      </div>
      {max > 1 ? (
        <form className="inline-form" onSubmit={resize}>
          <label className="field"><span>Shares per trade (1 to {max})</span>
            <input type="number" min={1} max={max} step={1} value={quantity} aria-invalid={!valid} onChange={(e) => setQuantity(e.target.value)} /></label>
          <button disabled={!valid || q === p.quantity}>Change</button>
        </form>
      ) : <p className="note">{plural(p.quantity, "share")} per trade, the most <code>max_test_quantity</code> allows.</p>}
    </>
  );
}

function AddStock() {
  const confirm = useConfirm();
  const command = useCommand();
  const [symbol, setSymbol] = useState("");
  const name = plain(symbol.trim().toUpperCase());
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!name) return;
    confirm({
      title: `Add ${name} to the watchlist?`, action: "Add", done: `${name} added`,
      body: <p>The app downloads its history and starts watching it. Trading stays off until you turn it on.</p>,
      run: async () => {
        await command("/api/watchlist/add", { symbol: name });
        setSymbol("");
      },
    });
  };
  return (
    <form className="inline-form" onSubmit={submit}>
      <input aria-label="NSE symbol to add" placeholder="NSE symbol" value={symbol} onChange={(e) => setSymbol(e.target.value)} />
      <button disabled={!name}>Add</button>
    </form>
  );
}
