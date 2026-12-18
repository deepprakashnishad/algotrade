import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { ApiError, post, useScanners } from "../api";
import { Select } from "../components/Filters";
import { PipelineResult } from "../components/PipelineResult";
import { Empty, Notice, Panel, useConfirm, useNotify } from "../components/ui";
import { daysAgo } from "../format";
import type { SavedPipeline, SavedScanner, ScannerKind, ScannersState, Universe } from "../types";

export function Scanners() {
  const { data, error } = useScanners();
  return (
    <>
      <h1>Scanners</h1>
      <Notice>A scanner is one filter with your settings. A pipeline runs the scanners you choose one after the other, and each sees only the stocks that passed the ones before. The result is a list of stocks, not a trade signal, and nothing is ordered.</Notice>
      {error && <Notice tone="critical">{error instanceof ApiError && error.status === 404
        ? "The running AlgoTrade is older than this page. Restart it to use scanners." : error.message}</Notice>}
      {data ? <Page state={data} /> : !error && <p className="empty" role="status">Loading…</p>}
    </>
  );
}

/** Sends a command whose answer is the new state. */
function useSend() {
  const client = useQueryClient();
  return async (path: string, body: object) => {
    const state = await post<ScannersState & { saved?: { id: string } }>(path, body);
    client.setQueryData(["scanners"], state);
    return state;
  };
}

function Page({ state }: { state: ScannersState }) {
  const [steps, setSteps] = useState<string[]>([]);
  const known = steps.filter((id) => state.scanners.some((s) => s.id === id));
  return (
    <>
      <MyScanners state={state} steps={known} add={(id) => setSteps([...known, id])} />
      <Pipeline state={state} steps={known} setSteps={setSteps} />
      {state.result && <PipelineResult key={state.result.scanned_at} result={state.result} />}
    </>
  );
}

// ---------------------------------------------------------------- scanners
function MyScanners({ state, steps, add }: { state: ScannersState; steps: string[]; add: (id: string) => void }) {
  const [editing, setEditing] = useState<SavedScanner | "new" | null>(null);
  const ask = useConfirm();
  const send = useSend();
  const remove = (s: SavedScanner) => ask({
    title: `Delete ${s.name}?`, body: "The scanner is removed from your saved ones.", action: "Delete", danger: true,
    run: () => send("/api/scanners/delete", { id: s.id }), done: `${s.name} deleted`,
  });
  return (
    <Panel title="My scanners" note="Saved on this computer"
      actions={editing === null && <button onClick={() => setEditing("new")}>New scanner</button>}>
      {editing === "new" && <Editor kinds={state.kinds} close={() => setEditing(null)} />}
      {state.scanners.length === 0 && editing === null && <Empty>No scanner yet. Create the first one, for example a lowest turnover.</Empty>}
      {state.scanners.length > 0 && (
        <div className="table-wrap" tabIndex={0} role="region" aria-label="My scanners">
          <table>
            <thead><tr><th>Name</th><th>Passes if</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>{state.scanners.map((s) => editing !== null && editing !== "new" && editing.id === s.id ? (
              <tr key={s.id} className="detail"><td colSpan={3}><Editor kinds={state.kinds} saved={s} close={() => setEditing(null)} /></td></tr>
            ) : (
              <tr key={s.id}>
                <td>{s.name}</td>
                <td>{s.problem ? <span className="loss">Can't be used: {s.problem}</span> : s.rule}</td>
                <td className="n">
                  <button className="quiet" disabled={steps.includes(s.id) || !!s.problem} onClick={() => add(s.id)} aria-label={`Add ${s.name} to the pipeline`}>
                    {steps.includes(s.id) ? "In pipeline" : "Add to pipeline"}</button>
                  <button className="quiet" onClick={() => setEditing(s)} aria-label={`Edit ${s.name}`}>Edit</button>
                  <button className="quiet" onClick={() => remove(s)} aria-label={`Delete ${s.name}`}>Delete</button>
                </td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

type Draft = Record<string, string>;
const draftOf = (kind: ScannerKind, params?: SavedScanner["params"]): Draft =>
  Object.fromEntries(kind.params.map((p) => [p.name, String((params && p.name in params ? params[p.name] : p.default) ?? "")]));

function Editor({ kinds, saved, close }: { kinds: ScannerKind[]; saved?: SavedScanner; close: () => void }) {
  const first = kinds.find((k) => k.id === saved?.kind) ?? kinds[0];
  const [kind, setKind] = useState(first);
  const [draft, setDraft] = useState(() => draftOf(first, saved?.kind === first.id ? saved.params : undefined));
  const [name, setName] = useState(saved?.name ?? "");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const send = useSend();
  const notify = useNotify();
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    const params = Object.fromEntries(kind.params.map((p) => [p.name, p.flag ? draft[p.name] === "true" : p.choices.length ? draft[p.name] : draft[p.name] === "" ? null : Number(draft[p.name])]));
    try {
      await send("/api/scanners/save", { ...(saved && { id: saved.id }), name, kind: kind.id, params });
      notify(`${name.trim()} saved`);
      close();
    } catch (x) {
      setError((x as Error).message);
      setBusy(false);
    }
  };
  return (
    <form className="form" onSubmit={submit} aria-label={saved ? `Edit ${saved.name}` : "New scanner"}>
      <div className="fields">
        <Select label="Looks at" value={kind.id} options={kinds.map((k) => [k.id, k.title])}
          onChange={(id) => { const k = kinds.find((x) => x.id === id)!; setKind(k); setDraft(draftOf(k)); }} />
        {kind.params.map((p) => p.flag ? (
          <label key={p.name} className="check"><input type="checkbox" checked={draft[p.name] === "true"}
            onChange={(e) => setDraft({ ...draft, [p.name]: String(e.target.checked) })} /> {p.label}</label>
        ) : p.choices.length ? (
          <Select key={p.name} label={p.label} value={draft[p.name]} options={p.choices} onChange={(v) => setDraft({ ...draft, [p.name]: v })} />
        ) : (
          <label key={p.name} className="field"><span>{p.label}</span>
            <input type="number" step={p.whole ? 1 : "any"} min={p.min ?? undefined} max={p.max ?? undefined} required={!p.optional}
              placeholder={p.optional ? "no limit" : undefined} value={draft[p.name]} onChange={(e) => setDraft({ ...draft, [p.name]: e.target.value })} /></label>
        ))}
        <label className="field"><span>Name</span><input value={name} maxLength={60} required onChange={(e) => setName(e.target.value)} /></label>
        <button className="primary" disabled={busy}>Save scanner</button>
        <button type="button" onClick={close}>Cancel</button>
      </div>
      <p className="note">{kind.about}{saved && " Changes apply to every pipeline that uses this scanner."}</p>
      {error && <Notice tone="critical">{error}</Notice>}
    </form>
  );
}

// ---------------------------------------------------------------- pipeline
function Pipeline({ state, steps, setSteps }: { state: ScannersState; steps: string[]; setSteps: (s: string[]) => void }) {
  const [saved, setSaved] = useState<SavedPipeline | null>(null);
  const [name, setName] = useState("");
  const [universe, setUniverse] = useState<Universe>("fno");
  const [own, setOwn] = useState("");
  const [day, setDay] = useState("");
  const [at, setAt] = useState("");
  const [error, setError] = useState("");
  const send = useSend();
  const ask = useConfirm();
  const notify = useNotify();
  const running = state.status === "running";
  const { watchlist, studied } = state.lists;
  const plan = { universe, steps, ...(universe === "own" && { symbols: own.split(/[\s,]+/).filter(Boolean) }) };

  const open = (id: string) => {
    const p = state.pipelines.find((x) => x.id === id) ?? null;
    setSaved(p);
    setName(p?.name ?? "");
    setUniverse(p?.universe ?? "fno");
    setOwn(p?.symbols.join(", ") ?? "");
    setSteps(p?.steps ?? []);
    setError("");
  };
  const attempt = async (work: () => Promise<unknown>) => {
    setError("");
    try {
      await work();
    } catch (x) {
      setError((x as Error).message);
    }
  };
  const save = (asNew: boolean) => attempt(async () => {
    const s = await send("/api/pipelines/save", { ...(saved && !asNew && { id: saved.id }), name, ...plan });
    setSaved(s.pipelines.find((p) => p.id === s.saved?.id) ?? null);
    notify(`${name.trim()} saved`);
  });
  const move = (i: number, by: number) => {
    const next = [...steps];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    setSteps(next);
  };
  return (
    <Panel title="Pipeline" note="The order matters only for “Keep the top”, which ranks the stocks that are still in"
      actions={state.pipelines.length > 0 && <Select label="Saved pipelines" value={saved?.id ?? ""} any="New pipeline" onChange={open}
        options={state.pipelines.map((p) => [p.id, p.name])} />}>
      {steps.length === 0 ? <Empty>Add scanners from the list above.</Empty> : (
        <ol className="steps">{steps.map((id, i) => {
          const s = state.scanners.find((x) => x.id === id)!;
          return (
            <li key={id}>
              <span><strong>{s.name}</strong> <span className="muted">{s.rule}</span></span>
              <span className="button-row">
                <button className="quiet" disabled={i === 0} onClick={() => move(i, -1)} aria-label={`Move ${s.name} up`}>↑</button>
                <button className="quiet" disabled={i === steps.length - 1} onClick={() => move(i, 1)} aria-label={`Move ${s.name} down`}>↓</button>
                <button className="quiet" onClick={() => setSteps(steps.filter((x) => x !== id))} aria-label={`Take ${s.name} out`}>Take out</button>
              </span>
            </li>
          );
        })}</ol>
      )}
      <div className="fields">
        <Select label="Start with" value={universe} onChange={(v) => setUniverse(v as Universe)} options={[
          ["fno", "All F&O stocks"], ["watchlist", `My watchlist (${watchlist.length})`],
          ["studied", `Large stocks from the study (${studied.length})`], ["own", "Other stocks"]]} />
        {universe === "own" && <label className="field grow"><span>NSE names, separated by commas</span>
          <input value={own} onChange={(e) => setOwn(e.target.value)} placeholder="RELIANCE, LT, TCS" /></label>}
        <label className="field"><span>Day (empty: latest)</span>
          <input type="date" value={day} max={daysAgo(0)} onChange={(e) => setDay(e.target.value)} /></label>
        <label className="field"><span>Time (empty: end of day, or now)</span>
          <input type="time" value={at} min="09:30" max="15:30" step={60} onChange={(e) => setAt(e.target.value)} /></label>
        <button className="primary" disabled={running || steps.length === 0}
          onClick={() => attempt(() => send("/api/pipelines/run", { ...plan, ...(day && { date: day }), ...(at && { time: at }) }))}>{running ? "Running…" : "Run pipeline"}</button>
      </div>
      <form className="fields" aria-label="Save pipeline" onSubmit={(e) => { e.preventDefault(); save(false); }}>
        <label className="field"><span>Pipeline name</span><input value={name} maxLength={60} required onChange={(e) => setName(e.target.value)} /></label>
        <button disabled={steps.length === 0}>{saved ? "Save changes" : "Save pipeline"}</button>
        {saved && <button type="button" disabled={steps.length === 0 || name.trim() === saved.name} onClick={() => save(true)}>Save as new</button>}
        {saved && <button type="button" className="quiet" onClick={() => ask({
          title: `Delete ${saved.name}?`, body: "Its scanners stay saved.", action: "Delete", danger: true, done: `${saved.name} deleted`,
          run: async () => { await send("/api/pipelines/delete", { id: saved.id }); open(""); },
        })}>Delete pipeline</button>}
      </form>
      {running && state.progress && (
        <div className="progress"><label>Loading prices, {state.progress.total === null ? "getting the list of stocks" : `${state.progress.done} of ${state.progress.total}`}
          <progress value={state.progress.done} max={state.progress.total ?? 1} /></label></div>
      )}
      {(error || (state.status === "failed" && state.error)) && <Notice tone="critical">{error || state.error}</Notice>}
    </Panel>
  );
}
