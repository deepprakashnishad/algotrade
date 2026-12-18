import { useConfig } from "../api";
import { Badge, Loaded, Notice, Panel } from "../components/ui";
import { num, words } from "../format";
import { plain, replayProblem, setupRule, tfText } from "../labels";
import type { Settings as Values, StrategyInfo } from "../types";

const text = (v: unknown) =>
  typeof v === "boolean" ? (v ? "Yes" : "No")
    : typeof v === "number" ? (Number.isInteger(v) ? num(v, 0) : String(v))
    : Array.isArray(v) ? v.join(", ") || "None"
    : v === null || v === "" ? "–" : String(v);

/** c_min_range_atr -> "C min range ATR"; the exact name is in the tooltip. */
export const settingName = (key: string) =>
  words(key)
    .replace(/\b(adx|atr|sma|dmi|vwap|stt|gst|sebi|nse|bse|sl|dp|r)\b/gi, (x) => x.toUpperCase())
    .replace(/ pct\b/, " %")
    .replace(/ s$/, ", seconds");

const List = ({ title, values }: { title: string; values: Values }) => (
  <Panel title={title}>
    <dl className="settings">{Object.entries(values).map(([k, v]) => <div key={k}><dt title={k}>{settingName(k)}</dt><dd>{text(v)}</dd></div>)}</dl>
  </Panel>
);

/** The market sessions a strategy may open positions in, on the profiles it runs on. */
export function sessionsText(s: StrategyInfo): string {
  const each = s.profiles.map((p) => {
    const allowed = s.allowed_sessions?.[p];
    return [p, !allowed ? "All sessions" : allowed.map(words).join(", ") || "No session"] as const;
  });
  const [first] = each;
  return each.every(([, x]) => x === first?.[1]) ? first?.[1] ?? "–" : each.map(([p, x]) => `${words(p)}: ${x}`).join(" · ");
}

export function Settings() {
  return (
    <>
      <h1>Settings</h1>
      <Notice>Read only. To change something, edit <code>config.toml</code> and restart. <code>docs/config.md</code> explains every setting.</Notice>
      <Loaded query={useConfig()}>{(c) => (
        <>
          <Panel title="Strategies" note="All of them trade at the same time, with one position per stock, except those marked replay only">
            <div className="table-wrap" tabIndex={0} role="region" aria-label="Strategies"><table>
              <thead><tr><th>Strategy</th><th>Version</th><th>Runs on</th><th>New positions in</th></tr></thead>
              <tbody>{c.strategies.map((s) => (
                <tr key={s.name}><td>{words(s.name)} {s.replay_only && <Badge>Replay only</Badge>}</td><td>{s.version}</td>
                  <td>{s.profiles.map((p) => `${words(p)} (${s.choices[p].map(tfText).join("; ")})`).join(" · ")}</td>
                  <td>{sessionsText(s)}</td></tr>
              ))}</tbody>
            </table></div>
          </Panel>
          <Panel title="Profiles" note="The timeframes each way of trading uses">
            <div className="table-wrap" tabIndex={0} role="region" aria-label="Profiles"><table>
              <thead><tr><th>Profile</th><th>Trend</th><th>Pullback</th><th>Execution</th><th>Entries</th><th>Setup lasts</th><th>Overnight</th><th>Replay</th><th>In use</th></tr></thead>
              <tbody>{c.profiles.map((p) => (
                <tr key={p.name}><td>{words(p.name)}</td><td>{p.timeframes.TREND}</td><td>{p.timeframes.PULLBACK}</td><td>{p.timeframes.EXECUTION}</td>
                  <td>{p.entry_rules ? `${p.entry_rules.first_entry}–${p.entry_rules.last_entry}` : "–"}</td><td>{p.entry_rules ? setupRule(p.entry_rules) : "–"}</td>
                  <td>{p.overnight ? "May hold" : "Never"}</td><td>{p.replay_problem ? `No: ${replayProblem(p)}` : "Yes"}</td>
                  <td>{c.active_profiles.includes(p.name) && <Badge tone="good">In use</Badge>}</td></tr>
              ))}</tbody>
            </table></div>
            {c.profiles.filter((p) => Object.keys(p.changes).length > 0).map((p) => (
              <p key={p.name}>{words(p.name)} uses its own values: {Object.entries(p.changes).map(([k, v]) => `${k} = ${text(v)}`).join(", ")}</p>
            ))}
            {c.profiles.some((p) => p.overnight && c.active_profiles.includes(p.name)) && (
              <Notice>Scalping and intraday positions close at {c.session.square_off.slice(0, 5)} every day. Swing and long-term positions stay open overnight, in paper trading and replays only. Their stop works only while the app is running.</Notice>
            )}
          </Panel>
          {c.variants.length > 0 && <Panel title="Variants" note="V0 places the orders. The others only record what they would have done.">
            <div className="table-wrap" tabIndex={0} role="region" aria-label="Variants"><table>
              <thead><tr><th>Variant</th><th>Description</th><th>Entry</th><th>Exit</th><th>Filters</th></tr></thead>
              <tbody>{c.variants.map((v) => (
                <tr key={v.id}><td>{v.id}</td><td>{v.description}</td><td>{words(v.entry_mode)}</td><td>{words(v.exit_mode)}</td><td>{v.filters.join(", ") || "–"}</td></tr>
              ))}</tbody>
            </table></div>
          </Panel>}
          <Panel title="Watchlist"><p>{c.watchlist.map(plain).join(", ")}</p></Panel>
          <div className="grid">
            <List title="Risk limits" values={c.risk} />
            <List title="Session" values={c.session} />
            {c.market_sessions && <List title="Market sessions" values={Object.fromEntries(c.market_sessions.sessions.map((s) => [s.name, `${s.start}–${s.end}`]))} />}
            <List title="Strategy" values={c.strategy} />
            <List title="Execution" values={c.execution} />
            <List title="Filters" values={c.filters} />
            <List title="Charges" values={c.charges} />
            <List title="Indicators" values={c.indicators} />
            <List title="Paper fills" values={c.paper} />
          </div>
        </>
      )}</Loaded>
    </>
  );
}
