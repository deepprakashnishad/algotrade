import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { isActive, post, useConfig, useReplay, useReplays, useSession } from "../api";
import { Select } from "../components/Filters";
import { BarChart } from "../components/charts";
import { DataBadge, Empty, Loaded, Notice, Panel, Stat, StatusBadge, useConfirm, useNotify } from "../components/ui";
import { dateTime, day, daysAgo, num, pct, r, tone, words } from "../format";
import { plain, plural, replayProblem, setupRule, tfText, variantOrder } from "../labels";
import { href, navigate } from "../router";
import type { Config, ReplayDetail, ReplayRun, Sample, Timeframes } from "../types";

export function Replays({ params }: { params: Record<string, string> }) {
  const config = useConfig();
  return (
    <>
      <h1>Replay</h1>
      <Notice>A replay runs the strategy over past candles. Results are hypothetical: no orders are placed, and real fills will differ.</Notice>
      {params.id && <Detail key={params.id} id={params.id} />}
      <History chosen={params.id} />
      <Loaded query={config}>{(c) => <Start config={c} />}</Loaded>
    </>
  );
}

const period = (run: ReplayRun) =>
  run.from ? `${day(run.from)} to ${day(run.to)}` : run.csv_dir ? `CSV: ${run.csv_dir.split(/[\\/]/).pop()}` : run.status === "unknown" ? run.id : "–";

function History({ chosen }: { chosen?: string }) {
  return (
    <Panel title="Runs">
      <Loaded query={useReplays()}>{(runs) => runs.length === 0 ? <Empty>No replays yet.</Empty> : (
        <div className="table-wrap" tabIndex={0} role="region" aria-label="Replay runs">
          <table>
            <thead><tr><th>Started</th><th>Strategy</th><th>Profile</th><th>Period</th><th>Status</th><th>Data</th><th className="n">Trades</th></tr></thead>
            <tbody>{runs.map((run) => (
              <tr key={run.id} className={run.id === chosen ? "open" : ""}>
                <td className="nowrap"><a href={href("replay", { id: run.id })} aria-current={run.id === chosen || undefined}>{dateTime(run.created_at)}</a></td>
                <td>{run.strategy ? words(run.strategy) : "–"}</td><td>{run.profile ? words(run.profile) : "–"}</td><td className="nowrap">{period(run)}</td>
                <td><StatusBadge run={run} /></td><td><DataBadge run={run} /></td><td className="n">{run.trades ?? "–"}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}</Loaded>
    </Panel>
  );
}

function Detail({ id }: { id: string }) {
  const query = useReplay(id);
  const confirm = useConfirm();
  const client = useQueryClient();
  const cancel = () => confirm({
    title: "Cancel this replay?", action: "Cancel the replay", danger: true, done: "Replay cancelled",
    body: <p>It can't be resumed.</p>,
    run: async () => {
      await post(`/api/replays/${encodeURIComponent(id)}/cancel`);
      await Promise.all([client.invalidateQueries({ queryKey: ["replay", id] }), client.invalidateQueries({ queryKey: ["replays"] })]);
    },
  });
  return (
    <Loaded query={query}>{(run) => (
      <Panel title={`Replay of ${dateTime(run.created_at)}`} note={run.profile ? `${run.strategy ? `${words(run.strategy)}, ` : ""}${words(run.profile)}: ${tfText(run.timeframes)}` : id}
        actions={<>
          {isActive(run) && <button onClick={cancel}>Cancel</button>}
          {run.results_available && !isActive(run) && <>
            <a href={href("performance", { run: id })}>Performance</a><a href={href("trades", { run: id })}>Trades</a></>}
        </>}>
        <p className="badges"><StatusBadge run={run} /><DataBadge run={run} /></p>
        {isActive(run) && <RunProgress run={run} />}
        {run.error && <Notice tone="critical">{run.error}</Notice>}
        {run.status === "unknown" && <Notice>This folder is from before runs were recorded, so its data source and settings aren't known.</Notice>}
        {run.profile && (
          <dl className="stats">
            <Stat label="Period" value={period(run)} hint={run.days === undefined ? undefined : plural(run.days, "trading day")} />
            <Stat label="Stocks" value={run.symbols?.length ?? "–"} hint={run.symbols?.slice(0, 4).map(plain).join(", ")} />
            <Stat label="Overnight" value={run.overnight ? "May hold" : "Never"} hint={run.square_off ? `closes at ${run.square_off.slice(0, 5)}` : undefined} />
            {run.entry_rules && <Stat label="Entries" value={`${run.entry_rules.first_entry}–${run.entry_rules.last_entry}`} hint={`setup lasts ${setupRule(run.entry_rules)}`} />}
            <Stat label="Assumed slippage" value={run.virtual_slippage_ticks === undefined ? "–" : plural(run.virtual_slippage_ticks, "tick")} hint="each way" />
            <Stat label="Out of sample from" value={run.out_of_sample_from ?? "–"} hint={run.oos ? `last ${pct(run.oos)} of days` : undefined} />
          </dl>
        )}
        {run.signals !== undefined && <NotTraded run={run} />}
        {run.status !== "failed" && !isActive(run) && <Comparison run={run} />}
      </Panel>
    )}</Loaded>
  );
}

function NotTraded({ run }: { run: ReplayRun }) {
  const reasons = Object.entries(run.not_traded ?? {});
  return (
    <>
      <p>{run.candles_checked !== undefined && `V0: ${plural(run.candles_checked, "red candle")} in entry hours, `}{plural(run.signals!, "signal")}, {plural(run.signal_trades ?? run.trades ?? 0, "trade")}.{reasons.length > 0 && " Not traded:"}</p>
      {reasons.length > 0 && <ul className="plain">{reasons.map(([why, n]) => <li key={why}>{n} × {why}</li>)}</ul>}
      <p className="note">Each stock is judged on its own: limits on open positions, trades a day, daily loss and exposure aren't applied.</p>
    </>
  );
}

function RunProgress({ run }: { run: ReplayRun }) {
  const p = run.progress;
  if (!p) return <p role="status">Starting…</p>;
  const text = p.phase === "download" ? `Downloading candles: ${p.done} of ${plural(p.total, "stock")}` : `Replaying: day ${p.done} of ${p.total}`;
  return (
    <div className="progress" role="status">
      <label>{text}<progress value={p.done} max={p.total || 1} /></label>
    </div>
  );
}

const SAMPLES: [Sample, string][] = [["ALL", "All days"], ["IN_SAMPLE", "In sample"], ["OUT_OF_SAMPLE", "Out of sample"]];

function Comparison({ run }: { run: ReplayDetail }) {
  const [sample, setSample] = useState<Sample>("ALL");
  const config = useConfig().data;
  if (!run.by_variant.length) return <Empty>No trades.</Empty>;
  const samples = SAMPLES.filter(([s]) => s === "ALL" || run.out_of_sample_from);
  const ids = [...new Set(run.by_variant.map((v) => v.variant))].sort(variantOrder(config));
  const get = (id: string, s: Sample) => run.by_variant.find((v) => v.variant === id && v.sample === s);
  const hasVariants = config?.strategies.find((s) => s.id === run.strategy_id)?.has_variants ?? true;
  const name = (id: string) => (hasVariants ? config?.variants.find((v) => v.id === id)?.description : words(run.strategy ?? ""));
  const single = ids.length === 1 && ids[0] === "V0";
  const few = run.by_variant.some((v) => v.sample === "ALL" && v.sample_warning);
  return (
    <>
      {few && <Notice tone="warning">{single ? "Under 30 trades" : "Some variants have under 30 trades"}, too few to judge.</Notice>}
      {run.out_of_sample_from && <p className="note">{single ? "Tune settings on the in-sample days only, then check them on the out-of-sample days." : "Choose a variant on the in-sample days, then check it on the out-of-sample days. With many variants, one will look good by luck."}</p>}
      {samples.length > 1 && (
        <div className="tabs" role="group" aria-label="Days">
          {samples.map(([s, text]) => <button key={s} aria-pressed={s === sample} onClick={() => setSample(s)}>{text}</button>)}
        </div>
      )}
      {!single && <BarChart title="Average net R per trade" note={samples.find(([s]) => s === sample)![1]} unit="Avg net R"
        rows={ids.map((id) => ({ label: id, hint: name(id), value: get(id, sample)?.expectancy_net_r ?? 0, trades: get(id, sample)?.trades ?? 0 }))} />}
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Variants compared">
        <table>
          <thead><tr><th>Variant</th><th>Description</th>{["Trades", "Win rate", "Avg net R", "Total R", "Profit factor", "Max drawdown"].map((h) => <th key={h} className="n">{h}</th>)}</tr></thead>
          <tbody>{ids.map((id) => {
            const m = get(id, sample);
            return (
              <tr key={id}>
                <td><a href={href("performance", { run: run.id, variant: id })}>{id}</a></td><td>{name(id) ?? "–"}</td>
                <td className="n">{m?.trades ?? 0}</td><td className="n">{pct(m?.win_rate)}</td>
                <td className={`n ${tone(m?.expectancy_net_r)}`}>{r(m?.expectancy_net_r)}</td><td className={`n ${tone(m?.total_net_r)}`}>{r(m?.total_net_r)}</td>
                <td className="n">{num(m?.profit_factor)}</td><td className="n">{m?.max_drawdown_r === undefined ? "–" : `${num(Math.abs(m.max_drawdown_r))} R`}</td>
              </tr>
            );
          })}</tbody>
        </table>
      </div>
    </>
  );
}

function Start({ config }: { config: Config }) {
  const client = useQueryClient();
  const notify = useNotify();
  const available = useSession().data?.replay_jobs_available ?? false;
  const running = useReplays().data?.some(isActive) ?? false;
  const [source, setSource] = useState("kite");
  const [name, setName] = useState(config.strategies[0]?.name ?? "");
  const strategy = config.strategies.find((s) => s.name === name);
  // A strategy brings its own candles, so only MTF ADX is tied to the profile's three.
  const problem = (p: Config["profiles"][number]) => (strategy && !strategy.has_variants ? "" : p.replay_problem);
  const [picked, setProfile] = useState("");
  const profile = picked || config.profiles.find((p) => (strategy?.profiles ?? config.active_profiles).includes(p.name) && !problem(p))?.name || "scalping";
  const choices = strategy?.choices[profile] ?? [];
  const [candle, setCandle] = useState("");
  const only = (tf?: Timeframes) => Object.values(tf ?? {})[0] ?? "";
  const timeframe = choices.length > 1 ? (choices.find((c) => only(c) === candle) ? candle : only(choices[0])) : "";
  const [from, setFrom] = useState(daysAgo(30));
  const [to, setTo] = useState(daysAgo(1));
  const [folder, setFolder] = useState("");
  const [synthetic, setSynthetic] = useState(false);
  const [oos, setOos] = useState("30");
  const shadows = strategy && !strategy.has_variants ? [] : config.variants.filter((v) => v.shadow);
  const [chosen, setChosen] = useState<string[]>(config.variants.filter((v) => v.shadow).map((v) => v.id));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const run = await post<ReplayRun>("/api/replay", {
        ...(name && { strategy: name }), ...(timeframe && { timeframe }), profile, oos: Number(oos) / 100,
        variants: ["V0", ...(shadows.length ? chosen : [])],
        ...(source === "kite" ? { source, from, to } : { source, csv_dir: folder.trim(), synthetic }),
      });
      await client.invalidateQueries({ queryKey: ["replays"] });
      notify("Replay started");
      navigate("replay", { id: run.id });
      window.scrollTo(0, 0);
    } catch (x) {
      setError((x as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel title="Start a replay">
      <form className="form" onSubmit={submit}>
        <div className="fields">
          {config.strategies.length > 1 && <Select label="Strategy" value={name} onChange={(v) => { setName(v); setProfile(""); setCandle(""); }}
            options={config.strategies.map((s) => [s.name, words(s.name)])} />}
          <Select label="Data" value={source} onChange={setSource} options={[["kite", "Kite history"], ["csv", "CSV files"]]} />
          {source === "kite" ? (
            <>
              <label className="field"><span>From</span><input type="date" required value={from} max={to} onChange={(e) => setFrom(e.target.value)} /></label>
              <label className="field"><span>To</span><input type="date" required value={to} min={from} onChange={(e) => setTo(e.target.value)} /></label>
            </>
          ) : (
            <label className="field grow"><span>Folder with one 1-minute CSV per stock</span>
              <input required value={folder} placeholder="D:\data\minutes" onChange={(e) => setFolder(e.target.value)} /></label>
          )}
          <label className="field"><span>Profile</span>
            <select value={profile} onChange={(e) => setProfile(e.target.value)}>
              {config.profiles.map((p) => <option key={p.name} value={p.name} disabled={!!problem(p)}>{words(p.name)}{problem(p) ? " (not possible)" : ""}</option>)}
            </select></label>
          {choices.length > 1 && <Select label="Candle" value={timeframe} onChange={setCandle} options={choices.map((c) => [only(c), only(c)])} />}
          <label className="field"><span>Out-of-sample days, %</span>
            <input type="number" required min={0} max={90} step={5} value={oos} onChange={(e) => setOos(e.target.value)} /></label>
        </div>
        {source === "csv" && (
          <label className="check"><input type="checkbox" checked={synthetic} onChange={(e) => setSynthetic(e.target.checked)} /> This data is synthetic (made up, not from the market)</label>
        )}
        <p className="note">{tfText(choices.length > 1 ? choices.find((c) => only(c) === timeframe) : choices[0] ?? config.profiles.find((p) => p.name === profile)?.timeframes)}.
          {source === "kite" && " Needs today's Kite login, and doesn't run during market hours."}
          {config.profiles.filter(problem).map((p) => ` ${words(p.name)} can't be replayed: ${replayProblem(p)}.`)}</p>
        {shadows.length > 0 && (
          <fieldset>
            <legend>Compare V0 with</legend>
            <div className="button-row">
              <button type="button" className="quiet" onClick={() => setChosen(shadows.map((v) => v.id))}>All</button>
              <button type="button" className="quiet" onClick={() => setChosen([])}>None</button>
            </div>
            <div className="variant-grid">{shadows.map((v) => (
              <label key={v.id} className="check"><input type="checkbox" checked={chosen.includes(v.id)}
                onChange={(e) => setChosen(e.target.checked ? [...chosen, v.id] : chosen.filter((x) => x !== v.id))} /> {v.id}: {v.description}</label>
            ))}</div>
          </fieldset>
        )}
        {error && <Notice tone="critical">{error}</Notice>}
        <div className="button-row">
          <button className="primary" disabled={busy || running || !available}>{busy ? "Starting…" : "Start replay"}</button>
          {running && <span className="note">A replay is already running. One runs at a time.</span>}
          {!available && <span className="note">Replays can't be started from here right now.</span>}
        </div>
      </form>
    </Panel>
  );
}
