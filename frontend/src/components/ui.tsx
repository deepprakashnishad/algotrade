import type { UseQueryResult } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import type { Metrics, ReplayRun, Trade } from "../types";
import { words } from "../format";

export type Tone = "neutral" | "good" | "warning" | "critical" | "info" | "live";
const ICON: Record<Tone, string> = { neutral: "", good: "✓", warning: "!", critical: "✕", info: "", live: "●" };

export function Badge({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span className={`badge ${tone}`}>
      {ICON[tone] && <span aria-hidden="true">{ICON[tone]}</span>}
      {children}
    </span>
  );
}

export function Panel(props: { title: string; note?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="panel" aria-label={props.title}>
      <header className="panel-head">
        <div>
          <h2>{props.title}</h2>
          {props.note && <p className="note">{props.note}</p>}
        </div>
        {props.actions && <div className="actions">{props.actions}</div>}
      </header>
      {props.children}
    </section>
  );
}

export function Stat(props: { label: string; value: ReactNode; tone?: string; hint?: ReactNode }) {
  return (
    <div className="stat">
      <dt>{props.label}</dt>
      <dd className={props.tone}>{props.value}</dd>
      {props.hint && <dd className="hint">{props.hint}</dd>}
    </div>
  );
}

export const Notice = ({ tone = "info", children }: { tone?: Tone; children: ReactNode }) => (
  <div className={`notice ${tone}`} role={tone === "critical" ? "alert" : undefined}>{children}</div>
);

export const Empty = ({ children }: { children: ReactNode }) => <p className="empty">{children}</p>;

export const Check = ({ ok }: { ok?: boolean | null }) =>
  ok === undefined || ok === null ? <span className="muted">–</span> : (
    <span className={ok ? "gain" : "loss"}>{ok ? "✓" : "✕"}<span className="sr-only">{ok ? " yes" : " no"}</span></span>
  );

/** Loading, error and data states in one place. Old data stays visible while new data loads. */
export function Loaded<T>({ query, children }: { query: UseQueryResult<T>; children: (data: T) => ReactNode }) {
  const { data, error, isPlaceholderData, refetch } = query;
  return (
    <>
      {error && (
        <Notice tone="critical">
          {error.message} <button onClick={() => refetch()}>Try again</button>
        </Notice>
      )}
      {data !== undefined ? (
        <div className={isPlaceholderData ? "stack refreshing" : "stack"}>{children(data)}</div>
      ) : (
        !error && <p className="empty" role="status">Loading…</p>
      )}
    </>
  );
}

export const SampleWarning = ({ metrics }: { metrics: Metrics }) =>
  metrics.trades > 0 && metrics.sample_warning ? (
    <Notice tone="warning">Only {metrics.trades} {metrics.trades === 1 ? "trade" : "trades"}. Under 30 is too few to judge whether this works.</Notice>
  ) : null;

/** What kind of result a trade is. REAL only means "went through the broker interface". */
export function ModeBadge({ trade }: { trade: Pick<Trade, "mode" | "run_mode"> }) {
  if (trade.mode === "REAL") {
    return trade.run_mode === "live" ? <Badge tone="live">Live</Badge> : <Badge tone="info">Paper</Badge>;
  }
  return <Badge>{trade.mode === "SHADOW" ? "Shadow" : "Replay"}</Badge>;
}

const DATA: Record<ReplayRun["data_label"], [Tone, string]> = {
  REAL: ["info", "Real market data"],
  SYNTHETIC: ["warning", "Synthetic data"],
  CSV_UNVERIFIED: ["warning", "CSV data, source not verified"],
  UNKNOWN: ["warning", "Data source not recorded"],
};
export const DataBadge = ({ run }: { run: Pick<ReplayRun, "data_label"> }) => {
  const [tone, text] = DATA[run.data_label] ?? DATA.UNKNOWN;
  return <Badge tone={tone}>{text}</Badge>;
};

const STATUS: Partial<Record<ReplayRun["status"], Tone>> = {
  completed: "good", failed: "critical", interrupted: "critical", running: "info", queued: "info",
};
export const StatusBadge = ({ run }: { run: Pick<ReplayRun, "status"> }) => (
  <Badge tone={STATUS[run.status]}>{run.status === "unknown" ? "Older run" : words(run.status)}</Badge>
);

// ------------------------------------------------------------------ dialogs
interface Question {
  title: string;
  body: ReactNode;
  action: string;
  danger?: boolean;
  run: () => Promise<unknown>;
  done?: string;
}

const Ask = createContext<(q: Question) => void>(() => {});
export const useConfirm = () => useContext(Ask);

const Notify = createContext<(text: string, tone?: Tone) => void>(() => {});
export const useNotify = () => useContext(Notify);

/** Nothing is sent until the confirmation button is pressed; a refusal stays on screen in the dialog. */
export function Dialogs({ children }: { children: ReactNode }) {
  const [question, setQuestion] = useState<Question | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [toast, setToast] = useState<{ text: string; tone: Tone } | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);

  const ask = useCallback((q: Question) => {
    setError("");
    setQuestion(q);
  }, []);
  const notify = useCallback((text: string, tone: Tone = "good") => setToast({ text, tone }), []);

  useEffect(() => {
    if (question) dialog.current?.showModal();
  }, [question]);
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 6000);
    return () => clearTimeout(t);
  }, [toast]);

  const close = () => {
    dialog.current?.close();
    setQuestion(null);
  };
  const confirm = async () => {
    if (!question || busy) return;
    setBusy(true);
    setError("");
    try {
      await question.run();
      close();
      if (question.done) notify(question.done);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Ask.Provider value={ask}>
      <Notify.Provider value={notify}>
        {children}
        {question && (
          <dialog ref={dialog} aria-labelledby="dialog-title" onCancel={(e) => { e.preventDefault(); if (!busy) close(); }}>
            <h2 id="dialog-title">{question.title}</h2>
            <div className="dialog-body">{question.body}</div>
            {error && <Notice tone="critical">{error}</Notice>}
            <div className="dialog-actions">
              <button onClick={close} disabled={busy} autoFocus>Cancel</button>
              <button className={question.danger ? "danger" : "primary"} onClick={confirm} disabled={busy}>
                {busy ? "Working…" : question.action}
              </button>
            </div>
          </dialog>
        )}
        <div className="toast-area" role="status">{toast && <div className={`toast ${toast.tone}`}>{toast.text}</div>}</div>
      </Notify.Provider>
    </Ask.Provider>
  );
}
