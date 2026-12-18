import type { ReactNode } from "react";
import { useConfig, useReplays } from "../api";
import { dateTime, natural, words } from "../format";
import { EXIT_REASONS, plain, strategyName } from "../labels";
import { navigate } from "../router";
import { DataBadge } from "./ui";

export type Values = Record<string, string>;

/** The address holds the filters. Changing one always goes back to the first page. */
export function useSetFilters(page: string, params: Values) {
  return (changes: Values) => {
    const next = { ...params, ...changes };
    if (!("offset" in changes)) delete next.offset;
    navigate(page, next, true);
  };
}

export function Select(props: {
  label: string; value: string; onChange: (v: string) => void; options: [value: string, text: string][]; any?: string;
}) {
  const known = props.options.some(([v]) => v === props.value) || (!props.value && props.any !== undefined);
  return (
    <label className="field">
      <span>{props.label}</span>
      <select value={props.value} onChange={(e) => props.onChange(e.target.value)}>
        {props.any !== undefined && <option value="">{props.any}</option>}
        {!known && <option value={props.value}>{props.value}</option>}
        {props.options.map(([v, text]) => <option key={v} value={v}>{text}</option>)}
      </select>
    </label>
  );
}

/** One row above everything it applies to. */
export function Filters({ params, set, trades, children }: {
  params: Values; set: (v: Values) => void; trades?: boolean; children?: ReactNode;
}) {
  const config = useConfig().data;
  const runs = (useReplays().data ?? []).filter((r) => r.results_available);
  const run = runs.find((r) => r.id === params.run);
  const symbols = [...new Set([...(run?.symbols ?? []), ...(config?.watchlist ?? [])].map(plain))].sort(natural);
  const strategies = config?.strategies ?? [];
  const picked = strategies.find((s) => s.id === (params.run ? run?.strategy_id : params.strategy));
  // Only some strategies have variants to choose from.
  const hasVariants = picked ? picked.has_variants : strategies.length === 0 || strategies.some((s) => s.has_variants);
  const variants = (config?.variants ?? []).map((v): [string, string] => [v.id, `${v.id} · ${v.description}`]);
  const clearable = Object.keys(params).filter((k) => !["run", "sort", "order"].includes(k) && !(k === "variant" && !trades && params[k] === "V0"));

  return (
    <div className="filters" role="group" aria-label="Filters">
      <Select label="Results from" value={params.run ?? ""} any="Paper and live trading"
        onChange={(v) => set({ run: v, mode: "", strategy: "", variant: "", symbol: "", profile: "" })}
        options={runs.map((r) => [r.id, `Replay ${dateTime(r.created_at)}${r.strategy && strategies.length > 1 ? ` · ${words(r.strategy)}` : ""}${r.profile ? ` · ${r.profile}` : ` · ${r.id}`}`])} />
      <label className="field"><span>From</span>
        <input type="date" value={params.date_from ?? ""} max={params.date_to} onChange={(e) => set({ date_from: e.target.value })} /></label>
      <label className="field"><span>To</span>
        <input type="date" value={params.date_to ?? ""} min={params.date_from} onChange={(e) => set({ date_to: e.target.value })} /></label>
      <Select label="Stock" value={params.symbol ?? ""} any="All stocks" onChange={(v) => set({ symbol: v })}
        options={symbols.map((s) => [s, s])} />
      {!params.run && (strategies.length > 1 || params.strategy) && (
        <Select label="Strategy" value={params.strategy ?? ""} any="All strategies" onChange={(v) => set({ strategy: v, variant: "" })}
          options={strategies.filter((s, i) => strategies.findIndex((x) => x.id === s.id) === i).map((s) => [s.id, strategyName(s.id, config)])} />
      )}
      {hasVariants && (
        <Select label="Variant" value={params.variant ?? ""} any={trades ? "All variants" : undefined}
          onChange={(v) => set({ variant: v })} options={variants} />
      )}
      {!params.run && (
        <Select label="Profile" value={params.profile ?? ""} any="All profiles" onChange={(v) => set({ profile: v })}
          options={(config?.profiles ?? []).map((p) => [p.name, words(p.name)])} />
      )}
      {trades && (
        <Select label="Exit reason" value={params.exit_reason ?? ""} any="All reasons" onChange={(v) => set({ exit_reason: v })}
          options={EXIT_REASONS.map((x) => [x, words(x)])} />
      )}
      {children}
      {clearable.length > 0 && (
        <button className="quiet" onClick={() => set(Object.fromEntries(clearable.map((k) => [k, ""])))}>Clear filters</button>
      )}
      {run && <div className="filter-note"><DataBadge run={run} /></div>}
    </div>
  );
}
