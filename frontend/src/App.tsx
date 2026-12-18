import { Component, useEffect, type ReactNode } from "react";
import { useLive, useSession } from "./api";
import { Badge, Dialogs, Notice } from "./components/ui";
import { clock, countdown, words } from "./format";
import { Alerts } from "./pages/Alerts";
import { Live } from "./pages/Live";
import { Opportunities } from "./pages/Opportunities";
import { Overview } from "./pages/Overview";
import { Performance } from "./pages/Performance";
import { Replays } from "./pages/Replays";
import { Scanners } from "./pages/Scanners";
import { Settings } from "./pages/Settings";
import { Trades } from "./pages/Trades";
import { href, useRoute } from "./router";
import { useTheme, type Theme } from "./theme";

const PAGES: Record<string, [title: string, page: (p: { params: Record<string, string> }) => ReactNode]> = {
  overview: ["Overview", Overview],
  live: ["Live", Live],
  scanners: ["Scanners", Scanners],
  opportunities: ["Opportunities", Opportunities],
  trades: ["Trades", Trades],
  performance: ["Performance", Performance],
  replay: ["Replay", Replays],
  alerts: ["Alerts", Alerts],
  settings: ["Settings", Settings],
};

const STALE_MS = 10_000;

/** A broken page shows its error; the header with the trading state stays. */
class Guard extends Component<{ children: ReactNode }, { error?: Error }> {
  state: { error?: Error } = {};
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  render() {
    return this.state.error
      ? <Notice tone="critical">This page failed to show: {this.state.error.message}. <button onClick={() => this.setState({ error: undefined })}>Try again</button></Notice>
      : this.props.children;
  }
}

export function App() {
  const route = useRoute();
  const page = PAGES[route.page] ? route.page : "overview";
  const [title, Page] = PAGES[page];
  useEffect(() => {
    document.title = `${title} · AlgoTrade`;
  }, [title]);
  return (
    <Dialogs>
      <div className="app">
        <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById("main")?.focus(); }}>Skip to content</a>
        <nav className="sidebar" aria-label="Pages">
          <div className="brand">AlgoTrade</div>
          {Object.entries(PAGES).map(([id, [text]]) => (
            <a key={id} href={href(id)} aria-current={id === page ? "page" : undefined}>{text}</a>
          ))}
        </nav>
        <div className="main-column">
          <Header />
          <main id="main" tabIndex={-1}><Guard key={page}><Page params={route.params} /></Guard></main>
        </div>
      </div>
    </Dialogs>
  );
}

export function Header() {
  const { data: s, error, dataUpdatedAt } = useLive();
  useSession();
  const [theme, setTheme] = useTheme();
  const stale = !!s?.trading && !!s.time && dataUpdatedAt - Date.parse(s.time) > STALE_MS;
  const unsure = !!error || stale;
  const left = countdown(s?.time, s?.square_off_at);
  return (
    <>
      <header className={`status ${s?.trading && s.mode === "live" ? "is-live" : ""}`}>
        <div className="badges">
          {s && (!s.trading ? <Badge>Not trading</Badge>
            : s.mode === "live" ? <Badge tone="live">LIVE: real money</Badge> : <Badge tone="info">Paper trading</Badge>)}
          {s?.trading && !unsure && (
            <>
              <Badge tone={s.feed === "CONNECTED" ? "good" : "critical"}>{s.feed === "CONNECTED" ? "Prices connected" : `Prices ${words(s.feed).toLowerCase()}`}</Badge>
              {s.kill_switch ? <Badge tone="critical">Kill switch: {words(s.kill_switch)}</Badge>
                : s.entries_blocked ? <Badge tone="warning">New trades blocked: {words(s.entries_blocked)}</Badge>
                : <Badge tone="good">New trades allowed</Badge>}
              {s.square_off === "FAILED" ? <Badge tone="critical">Square-off failed</Badge>
                : s.square_off === "FLATTENING" ? <Badge tone="warning">Closing positions</Badge>
                : left && <span className="muted">Intraday closes in {left}</span>}
            </>
          )}
        </div>
        <div className="status-right">
          {s?.trading && s.time && <time className="clock">{clock(s.time, true)} IST</time>}
          <select aria-label="Colours" value={theme} onChange={(e) => setTheme(e.target.value as Theme)}>
            <option value="system">System colours</option><option value="light">Light</option><option value="dark">Dark</option>
          </select>
        </div>
      </header>
      {error ? (
        <Notice tone="critical">No connection to AlgoTrade{s ? "; what you see may be old" : ""}. {error.message}{s?.trading && " If it stopped with positions open, check them in Kite."}</Notice>
      ) : stale && (
        <Notice tone="critical">The trading loop stopped reporting at {clock(s?.time, true)}. What you see is old. Check your positions in Kite.</Notice>
      )}
    </>
  );
}
