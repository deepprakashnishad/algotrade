import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { ApiError, post, useOpportunity } from "../api";
import { ChanceChart, CONDITIONS, MoveChart, OpportunityTable } from "../components/Opportunity";
import { Select, useSetFilters, type Values } from "../components/Filters";
import { Empty, Notice, Panel, Stat } from "../components/ui";
import { clock, dateTime, daysAgo, pct } from "../format";
import type { OpportunityState } from "../types";

/** Stocks in the charts and the table before "Show all". */
const FIRST = 25;

export function Opportunities({ params }: { params: Values }) {
  const { data, error } = useOpportunity();
  return (
    <>
      <h1>Opportunities</h1>
      <Notice tone="warning"><strong>Archived on 17 December 2026. Don't base decisions on this list.</strong> Checked on 182 other stocks, it did not pick active stocks consistently better than simple measures such as the average daily range.</Notice>
      <Notice>The page stays for looking things up. It estimates the size of the move until 15:00, never up or down. It isn't a trade signal, and nothing is ordered.</Notice>
      {error && <Notice tone="critical">{error instanceof ApiError && error.status === 404
        ? "The running AlgoTrade is older than this page. Restart it to use the scanner." : error.message}</Notice>}
      {data ? <><Start state={data} params={params} /><Result state={data} params={params} /></> : !error && <p className="empty" role="status">Loading…</p>}
    </>
  );
}

function Start({ state, params }: { state: OpportunityState; params: Values }) {
  const set = useSetFilters("opportunities", params);
  const client = useQueryClient();
  const [own, setOwn] = useState("");
  const [error, setError] = useState("");
  const { watchlist, studied } = state.lists;
  const list = params.list || "fno";
  // The server knows the F&O stocks: none are sent for them.
  const symbols = list === "fno" ? undefined : list === "own" ? own.split(/[\s,]+/).filter(Boolean) : list === "studied" ? studied : watchlist;
  const running = state.status === "running";
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError("");
    try {
      client.setQueryData(["opportunity"], await post<OpportunityState>("/api/opportunity", { symbols, ...(params.date && { date: params.date }) }));
    } catch (x) {
      setError((x as Error).message);
    }
  };
  return (
    <Panel title="Scan" note="Loads 15-minute prices from Kite. The very first scan also loads 18 months of history, which takes several minutes for all F&O stocks. Later ones take one or two minutes.">
      <form className="form" onSubmit={submit}>
        <div className="fields">
          <Select label="Stocks" value={list} onChange={(v) => set({ list: v })} options={[
            ["fno", "All F&O stocks"],
            ...(watchlist.length ? [["watchlist", `My watchlist (${watchlist.length})`] as [string, string]] : []),
            ["studied", `Large stocks from the study (${studied.length})`], ["own", "Other stocks"]]} />
          {list === "own" && <label className="field grow"><span>NSE names, separated by commas</span>
            <input value={own} onChange={(e) => setOwn(e.target.value)} placeholder="RELIANCE, LT, TCS" /></label>}
          <label className="field"><span>Day (empty: latest)</span>
            <input type="date" value={params.date ?? ""} max={daysAgo(0)} onChange={(e) => set({ date: e.target.value })} /></label>
          <button className="primary" disabled={running || symbols?.length === 0}>{running ? "Scanning…" : "Scan now"}</button>
        </div>
      </form>
      {running && state.progress && (
        <div className="progress"><label>Loading prices, {state.progress.total === null ? "getting the list of stocks" : `${state.progress.done} of ${state.progress.total}`}
          <progress value={state.progress.done} max={state.progress.total ?? 1} /></label></div>
      )}
      {(error || (state.status === "failed" && state.error)) && <Notice tone="critical">{error || state.error}</Notice>}
    </Panel>
  );
}

function Result({ state, params }: { state: OpportunityState; params: Values }) {
  const set = useSetFilters("opportunities", params);
  const [all, setAll] = useState(false);
  const [find, setFind] = useState("");
  const { result, available, times, status } = state;
  if (!result) return status === "running" ? null : <Panel title="Result"><Empty>No scan yet. Useful times are just after 09:45, 11:15 and 13:15.</Empty></Panel>;
  const last = result.moments[result.moments.length - 1];
  const moment = result.moments.find((m) => m.at === params.at) ?? last;
  const newer = available && !params.date && status !== "running"
    && (available.date > result.date ? available.date > result.scanned_at.slice(0, 10) || available.at > clock(result.scanned_at) : available.date === result.date && available.at > last.at);
  const many = moment.readings.filter((r) => r.count >= 4).length;
  const over = moment.readings.filter((r) => r.was_big !== null);
  const matching = moment.readings.filter((r) => r.symbol.includes(find.trim().toUpperCase()));
  const shown = { ...moment, readings: all ? matching : matching.slice(0, FIRST) };
  const top = Math.max(0.001, ...result.moments.flatMap((m) => m.readings.flatMap((r) => [r.expected, r.usual]))) * 1.05;
  return (
    <>
      {newer && <Notice tone="warning">Prices until {available.at} today should be ready. Scan again to see them.</Notice>}
      <Panel title={`${result.date}, prices until ${moment.at}`} note={`Scanned ${dateTime(result.scanned_at)}`}
        actions={<div className="tabs" role="group" aria-label="Time of day">{times.map((t) => (
          <button key={t} aria-pressed={t === moment.at} disabled={!result.moments.some((m) => m.at === t)} onClick={() => set({ at: t })}>{t}</button>
        ))}</div>}>
        <dl className="stats">
          <Stat label="Stocks judged" value={moment.readings.length} />
          <Stat label="4 or more conditions" value={many} hint="The most active group" />
          <Stat label="Highest chance" value={moment.readings.length ? pct(moment.readings[0].chance) : "–"} hint={`Average day: ${pct(moment.average_chance)}`} />
          {over.length > 0 && <Stat label="Big moves that followed" value={`${over.filter((r) => r.was_big).length} of ${over.length}`} hint="Known after the day ended" />}
        </dl>
        {result.failed.length > 0 && <Notice tone="warning">Kite sent no prices for {result.failed.join(", ")}. Scan again to try once more.</Notice>}
        {moment.skipped.length > 0 && <p className="note">Not judged, because of too little history, a missing candle or a gap of 20%: {moment.skipped.join(", ")}</p>}
      </Panel>
      {moment.readings.length > 0 && (
        <>
          {moment.readings.length > FIRST && (
            <div className="filters" role="group" aria-label="Stocks shown">
              <label className="field"><span>Find a stock</span><input type="search" value={find} onChange={(e) => setFind(e.target.value)} /></label>
              <p className="filter-note muted" role="status">Showing {shown.readings.length} of {matching.length}, the highest chances first</p>
              {matching.length > FIRST && <button className="quiet" onClick={() => setAll(!all)}>{all ? `Show the first ${FIRST}` : `Show all ${matching.length}`}</button>}
            </div>
          )}
          {shown.readings.length === 0 && <Empty>No scanned stock matches.</Empty>}
          {shown.readings.length > 0 && <div className="grid">
            <div className="panel"><ChanceChart moment={shown} /></div>
            <div className="panel"><MoveChart moment={shown} top={top} /></div>
          </div>}
          <Panel title="Why" note={`Which conditions are true for ${shown.readings.length === 1 ? "this stock" : "these stocks"}. More of them means a higher chance.`}>
            <OpportunityTable moment={shown} />
          </Panel>
        </>
      )}
      <Panel title="How to read it">
        <ul className="plain">
          <li>Even at the top of the list, about three of four stocks do not make a big move.</li>
          <li>The expected move is an average that a few large moves pull up. Only about 37 of 100 stocks reach it, and it is about 5% too high.</li>
          <li>Averaged over many days the chances fit what happened. On a single day they can be far off, because all stocks tend to be quiet or active together.</li>
          <li>A condition is true when today is in the top fifth of the stock's own last 250 days or so.</li>
          {Object.values(CONDITIONS).map(([name, text]) => <li key={name}><strong>{name}:</strong> {text}.</li>)}
          <li><strong>Quiet 5 days:</strong> The last five days were unusually narrow. This lowers the chance.</li>
        </ul>
      </Panel>
    </>
  );
}
