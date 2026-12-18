import { query, useConfig, usePerformance, useReplays, useReports, useSession } from "../api";
import { BarChart, Histogram, LineChart } from "../components/charts";
import { Filters, useSetFilters, type Values } from "../components/Filters";
import { GroupTable, Tiles } from "../components/Results";
import { Empty, Loaded, Notice, Panel, SampleWarning } from "../components/ui";
import { dateTime, words } from "../format";
import { strategyName, variantOrder } from "../labels";

export function Performance({ params }: { params: Values }) {
  const set = useSetFilters("performance", params);
  const mode = useSession().data?.mode;
  const config = useConfig().data;
  const variant = params.variant || "V0";
  // Paper and live fills are never added together.
  const scope = params.run ? {} : { run_mode: mode };
  const performance = usePerformance({ ...params, ...scope, variant }, !!params.run || !!mode);
  const run = useReplays().data?.find((r) => r.id === params.run);
  const reports = useReports().data ?? [];
  const name = (id: string) => config?.variants.find((v) => v.id === id)?.description;
  const order = variantOrder(config);
  const strategy = strategyName(params.run ? run?.strategy_id : params.strategy, config);
  const id = params.run ? run?.strategy_id : params.strategy;
  const hasVariants = config?.strategies.find((s) => s.id === id)?.has_variants ?? true;
  const several = (config?.strategies.length ?? 0) > 1;
  const simulated = params.run ? "Replay results are hypothetical: fills are simulated from past candles."
    : variant !== "V0" ? "Shadow results are hypothetical: no orders were placed."
    : mode === "paper" ? "Paper results: simulated fills on live prices." : "";
  return (
    <>
      <h1>Performance</h1>
      <Filters params={{ ...params, variant }} set={set} />
      {simulated && <Notice>{simulated}</Notice>}
      {run?.index_points && <Notice tone="warning">This run followed an index in points, without charges. An index can't be bought, so rupee amounts are points.</Notice>}
      {run?.data_label === "SYNTHETIC" && (
        <Notice tone="warning">This run used synthetic data. It says nothing about how the strategy does in a real market.</Notice>
      )}
      <Loaded query={performance}>{(p) => (
        <>
          <Panel title={p.by_variant.length > 1 || p.variant !== "V0" ? `Variant ${p.variant}` : strategy || "Results"}
            note={p.by_strategy.length > 1 && !strategy ? "All strategies together" : hasVariants ? name(p.variant) : undefined}>
            {p.metrics.trades === 0 ? <Empty>No closed trades match.</Empty> : <><SampleWarning metrics={p.metrics} /><Tiles metrics={p.metrics} /></>}
          </Panel>
          {p.metrics.trades > 0 && (
            <>
              <div className="grid">
                <div className="panel"><LineChart title="Running total" note="Net R, trade by trade"
                  points={p.curve.map((c) => ({ label: dateTime(c.exit_ts), value: c.total_r, detail: c.symbol }))} /></div>
                <div className="panel"><LineChart title="Drawdown" note="Net R below the best total so far"
                  points={p.curve.map((c) => ({ label: dateTime(c.exit_ts), value: c.drawdown_r, detail: c.symbol }))} /></div>
                <div className="panel"><Histogram title="Trades by net result" note="Each column is 1 R wide and labelled with its lower end"
                  values={p.curve.flatMap((c) => (c.net_r === null ? [] : [c.net_r]))} /></div>
                {p.by_variant.length > 1 && <div className="panel"><BarChart title="Average net R per trade" unit="Avg net R"
                  note="The variants trade the same setups, so don't add them up"
                  rows={[...p.by_variant].sort((a, b) => order(a.group, b.group)).map((g) => ({ label: g.group, hint: name(g.group), value: g.expectancy_net_r ?? 0, trades: g.trades }))} /></div>}
              </div>
              {(several || p.by_strategy.length > 1) && <Panel title="By strategy" note="Each profile and timeframe on its own"><GroupTable name="Strategy" rows={p.by_strategy} /></Panel>}
              <Panel title="By stock"><GroupTable name="Stock" rows={p.by_symbol} /></Panel>
              <div className="grid">
                <Panel title="By entry time" note="Half-hour blocks"><GroupTable name="From" rows={p.by_time} /></Panel>
                {!!p.by_session?.length && <Panel title="By market session" note="The session of the actual entry"><GroupTable name="Session" rows={p.by_session} label={words} /></Panel>}
                {!!p.by_direction?.length && <Panel title="Long and short"><GroupTable name="Direction" rows={p.by_direction} /></Panel>}
                {!!p.by_month?.length && <Panel title="By month"><GroupTable name="Month" rows={p.by_month} /></Panel>}
                <Panel title="By exit reason"><GroupTable name="Exit reason" rows={p.by_exit_reason} label={words} /></Panel>
              </div>
            </>
          )}
        </>
      )}</Loaded>
      <Panel title="Download reports" note={`${params.run ? "The whole replay run" : "All paper, live and shadow trades"}. The filters above don't apply.`}>
        <ul className="downloads">{reports.map((f) => (
          <li key={f.filename}><a href={`/reports/${f.filename}${query({ run: params.run })}`} download>{words(f.name)}</a></li>
        ))}</ul>
      </Panel>
    </>
  );
}
