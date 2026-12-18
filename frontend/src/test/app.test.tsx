import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { spread } from "../components/Setups";
import { strategyName } from "../labels";
import { sessionsText } from "../pages/Settings";
import { config, consolidated, fakeServer, liquid, liquidityKind, live, open, opportunity, Refusal, replay, scanners, setup, stock, timeframes } from "./fake";

const user = userEvent.setup();
const button = (name: string | RegExp) => screen.findByRole("button", { name });

async function openStock() {
  open("live");
  await user.click(await button(/INFY/));
}
const dialog = async () => within(await screen.findByRole("dialog"));

describe("commands", () => {
  it("sends nothing until confirmed, and nothing when cancelled", async () => {
    const { posts } = fakeServer();
    await openStock();
    await user.click(await button("Turn on"));
    expect((await dialog()).getByText(/paper orders/)).toBeTruthy();
    expect(posts).toEqual([]);
    await user.click((await dialog()).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(posts).toEqual([]);

    await user.click(await button("Turn on"));
    await user.click((await dialog()).getByRole("button", { name: "Turn on" }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ path: "/api/stock/7/enable", body: {} });
  });

  it("says real money in live mode", async () => {
    fakeServer({
      "/api/session": { token: "t", mode: "live", trading: true, strategies: ["S"], replay_jobs_available: true },
      "/api/state": () => live({ mode: "live" }),
    });
    await openStock();
    expect(screen.getByText("LIVE: real money")).toBeTruthy();
    await user.click(await button("Turn on"));
    expect((await dialog()).getByText("real orders with your money")).toBeTruthy();
  });

  it("keeps a refusal on screen", async () => {
    fakeServer({ "/api/watchlist/remove": new Refusal(400, "close the open position before removing the stock") });
    await openStock();
    await user.click(await button("Remove"));
    await user.click((await dialog()).getByRole("button", { name: "Remove" }));
    expect(await (await dialog()).findByText(/close the open position/)).toBeTruthy();
  });

  it("does not offer a quantity over the cap", async () => {
    const { posts } = fakeServer();
    await openStock();
    const quantity = await screen.findByLabelText(/Shares per trade/);
    await user.clear(quantity);
    await user.type(quantity, "3{Enter}");
    expect((await button("Change") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(posts).toEqual([]);
  });

  it("gets a new token once when the app was restarted", async () => {
    let token = 1;
    const { posts } = fakeServer({
      "/api/session": () => ({ token: `t${token}`, mode: "paper", trading: true, strategies: ["S"], replay_jobs_available: true }),
      "/api/stock/7/enable": (_: unknown, init?: RequestInit) =>
        (init!.headers as Record<string, string>)["X-AlgoTrade-Token"] === `t${token}` ? {} : new Refusal(403, "wrong token", "FORBIDDEN"),
    });
    await openStock();
    token = 2;
    await user.click(await button("Turn on"));
    await user.click((await dialog()).getByRole("button", { name: "Turn on" }));
    expect(await screen.findByText("Trading is on for INFY")).toBeTruthy();
    expect(posts.map((p) => p.token)).toEqual(["t1", "t2"]);
  });
});

describe("trading state", () => {
  it("names conditions after the profile's own timeframes", async () => {
    fakeServer();
    await openStock();
    expect(await screen.findByText("15m SMA 20 rising")).toBeTruthy();
    expect(screen.getByText("1h ADX rising")).toBeTruthy();
  });

  it("warns when the trading loop stopped, and hides its old state", async () => {
    fakeServer({ "/api/state": () => live({ time: new Date(Date.now() - 60_000).toISOString() }) });
    open("overview");
    expect(await screen.findByText(/trading loop stopped reporting/)).toBeTruthy();
    expect(screen.queryByText("New trades allowed")).toBeNull();
  });

  it("warns when the app is gone", async () => {
    fakeServer({ "/api/state": () => { throw new TypeError("refused"); } });
    open("overview");
    expect(await screen.findByText(/No connection to AlgoTrade/)).toBeTruthy();
  });

  it("shows the kill switch", async () => {
    fakeServer({ "/api/state": () => live({ kill_switch: "DAILY_LOSS" }) });
    open("overview");
    expect(await screen.findByText(/Kill switch: Daily loss/)).toBeTruthy();
  });

  it("shows positions and stocks of a strategy without its own report", async () => {
    const position = { id: "p1", strategy: "breakout:swing", symbol: "TCS", side: "SELL" as const, qty: 3, state: "OPEN", overnight: true,
      entry_price: 3500, ltp: 3480, pnl: 55.5, stop: 3520, target: 3400, stop_on: null, opened_at: "2026-12-10T10:20:00+05:30" };
    const candle = { start: "2026-12-16T10:15+05:30", close: 3481, need: 250 };
    const watched = [{ token: 1, symbol: "TCS", ltp: 3480, in_position: true, candles: { EXECUTION: { ...candle, count: 300 } } },
      { token: 2, symbol: "SBIN", ltp: 800, in_position: false, candles: { EXECUTION: { ...candle, count: 40 } } }];
    fakeServer({ "/api/state": () => live({ positions: [position], strategies: { "breakout:swing": {
      profile: "swing", timeframes: { EXECUTION: "15m" }, monitored: 2, active_setups: 0, stocks: [], shadow: {}, watched } } }) });
    open("live");
    expect(await screen.findByText("+₹55.50")).toBeTruthy();
    expect(screen.getByText("3,520.00")).toBeTruthy();
    expect(screen.getByText("Short")).toBeTruthy();
    expect(screen.getByText(/Warming up: 40 of 250 candles/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Add|Turn/ })).toBeNull();
  });

  it("doesn't list the setup of an open trade as waiting", async () => {
    const state = (phase: string) => live({ strategies: { S: { profile: "swing", timeframes, monitored: 1, active_setups: 0, stocks: [{ ...stock, phase }], shadow: {} } } });
    fakeServer({ "/api/state": () => state("IN_TRADE") });
    open("overview");
    const panel = within(await screen.findByRole("region", { name: "Setups being watched" }));
    expect(panel.getByText("None right now.")).toBeTruthy();
  });

  it("names the strategy in the tabs when there are several", async () => {
    const s = { timeframes, monitored: 1, active_setups: 0, stocks: [stock], shadow: {} };
    fakeServer({ "/api/state": () => live({ strategies: { "mtf:swing": { ...s, profile: "swing" }, "breakout:intraday": { ...s, profile: "intraday" } } }) });
    open("live");
    expect(await button("Mtf · Swing")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Breakout · Intraday" })).toBeTruthy();
  });

  it("has no controls when only the dashboard runs", async () => {
    fakeServer({ "/api/state": () => ({ trading: false, mode: "paper", summary_real: { trades: 0, sample_warning: true }, stock_metrics: {} }) });
    open("live");
    expect(await screen.findByText(/trading app isn't running/)).toBeTruthy();
    expect(screen.getByText("Not trading")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Add|Turn/ })).toBeNull();
  });
});

describe("results", () => {
  const performance = {
    variant: "V0", metrics: { trades: 3, sample_warning: true, win_rate: 1, total_net_r: 4 }, by_symbol: [], by_exit_reason: [], by_time: [],
    curve: [{ trade_id: "a", exit_ts: "2026-12-02T10:00:00+05:30", symbol: "INFY", net_r: 4, total_r: 4, drawdown_r: 0 }],
    by_variant: [{ group: "V0", trades: 3, sample_warning: true, expectancy_net_r: 1.3 }],
    by_strategy: [],
  };

  it("labels synthetic, hypothetical and too few trades", async () => {
    fakeServer({ "/api/replays": { items: [replay] }, "/api/performance": performance });
    open("performance?run=r1");
    expect(await screen.findByText(/used synthetic data/)).toBeTruthy();
    expect(screen.getByText(/Replay results are hypothetical/)).toBeTruthy();
    expect(await screen.findByText(/Only 3 trades/)).toBeTruthy();
  });

  it("never adds paper and live trades together", async () => {
    const { asked } = fakeServer({ "/api/performance": performance });
    open("performance");
    await waitFor(() => expect(asked.some((u) => u.startsWith("/api/performance") && u.includes("run_mode=paper"))).toBe(true));
    await screen.findByText(/Only 3 trades/);
    expect(asked.filter((u) => u.startsWith("/api/performance") && !u.includes("run_mode="))).toEqual([]);
  });

  it("starts a replay with the chosen settings", async () => {
    const { posts } = fakeServer({ "/api/replay": { ...replay, id: "r2", status: "queued" }, "/api/replays/r2": { ...replay, id: "r2", by_variant: [] } });
    open("replay");
    expect((await screen.findByRole("option", { name: /Long term/ }) as HTMLOptionElement).disabled).toBe(true);
    await user.click(screen.getByRole("button", { name: "None" }));
    await user.click(await button("Start replay"));
    await waitFor(() => expect(location.hash).toBe("#/replay?id=r2"));
    expect(posts[0]).toMatchObject({ path: "/api/replay", body: { source: "kite", profile: "swing", oos: 0.3, variants: ["V0"] } });
  });

  const breakout = { name: "breakout", id: "breakout", version: "1", symbols: ["NSE:TCS", "NSE:SBIN"], profiles: ["intraday", "swing"], single_timeframe: true, has_variants: false,
    choices: { swing: [{ EXECUTION: "15m" }, { EXECUTION: "1h" }], "long-term": [{ EXECUTION: "1d" }] } };
  const two = { ...config, strategies: [...config.strategies, breakout] };

  it("replays any strategy on the candle chosen, without variants", async () => {
    const run = { ...replay, id: "r2", strategy: "breakout", signals: 5, not_traded: { "order not filled": 2 } };
    const { posts } = fakeServer({ "/api/config": two, "/api/replay": run, "/api/replays/r2": { ...run, by_variant: [] } });
    open("replay");
    await user.selectOptions(await screen.findByLabelText("Strategy"), "breakout");
    expect(screen.queryByText("Compare V0 with")).toBeNull();
    expect((screen.getByRole("option", { name: "Long term" }) as HTMLOptionElement).disabled).toBe(false);
    await user.selectOptions(screen.getByLabelText("Candle"), "1h");
    await user.click(await button("Start replay"));
    expect(await screen.findByText(/2 × order not filled/)).toBeTruthy();
    expect(posts[0].body).toMatchObject({ strategy: "breakout", profile: "swing", timeframe: "1h", variants: ["V0"] });
  });

  it("names the strategy even if there is only one", async () => {
    fakeServer();
    open("replay");
    expect((await screen.findByLabelText("Strategy") as HTMLSelectElement).value).toBe("mtf_adx");
  });

  it("marks a replay-only strategy in the settings", async () => {
    fakeServer({ "/api/config": { ...config, strategies: [...config.strategies, { ...breakout, choices: { ...breakout.choices, intraday: [{ EXECUTION: "5m" }] }, replay_only: true }] } });
    open("settings");
    expect(within((await screen.findByText("Replay only")).closest("tr")!).getByText(/Breakout/)).toBeTruthy();
  });

  it("shows what a replay will use before it starts", async () => {
    fakeServer({ "/api/config": two });
    open("replay");
    await user.selectOptions(await screen.findByLabelText("Strategy"), "breakout");
    expect(screen.getByText("TCS, SBIN")).toBeTruthy();
    expect(screen.getByText("may stay open overnight")).toBeTruthy();
  });

  it("links a replay's results to the trades of that variant and those days", async () => {
    const m = { variant: "V0", trades: 2, sample_warning: true };
    const run = { ...replay, out_of_sample_from: "2026-12-01", by_variant: [{ ...m, sample: "ALL" }, { ...m, sample: "IN_SAMPLE", trades: 1 }] };
    fakeServer({ "/api/replays/r1": run });
    open("replay?id=r1");
    expect((await screen.findByRole("link", { name: "2 trades of V0" })).getAttribute("href")).toBe("#/trades?run=r1&variant=V0");
    await user.click(await button("In sample"));
    expect(screen.getByRole("link", { name: "1 trade of V0" }).getAttribute("href")).toBe("#/trades?run=r1&variant=V0&date_to=2026-11-30");
  });

  it("compares market sessions, and only when asked to", async () => {
    const market_sessions = { enabled: true, sessions: [{ name: "opening", start: "09:15", end: "11:00" }, { name: "mid", start: "11:00", end: "12:30" }] };
    const cell = { sample: "ALL", trades: 40, sample_warning: false, signals: 50, rejected: 10, session_blocked: 0, avg_trades_per_day: 1, net_per_hour: -2.5, net_pnl: -90, win_rate: 0.4, expectancy_net_r: -0.2514, profit_factor: 0.72, max_drawdown_r: 12.3, avg_duration_s: 600 };
    const none = { sample: "ALL", trades: 0, sample_warning: true, signals: 7, rejected: 7, session_blocked: 7, avg_trades_per_day: 0, net_per_hour: 0 };
    const session_comparison = { sessions: market_sessions.sessions, target_rr: "1:2", conclusion: "No session stood out.",
      independent: [{ ...cell, session: "all" }, { ...cell, session: "opening" }, { ...none, session: "mid" }],
      attribution: [{ ...cell, session: "all" }, { ...cell, session: "opening", trades: 41 }, { ...none, session: "mid" }],
      findings: [{ session: "opening", notes: ["Can't be told from zero."] }] };
    const run = { ...replay, id: "r2" };
    const { posts } = fakeServer({ "/api/config": { ...config, market_sessions }, "/api/replay": run, "/api/replays/r2": { ...run, by_variant: [], session_comparison } });
    open("replay");
    await user.click(await screen.findByLabelText(/Compare market sessions: opening 09:15–11:00, mid 11:00–12:30/));
    await user.click(await button("Start replay"));
    const table = within(await screen.findByRole("region", { name: "Sessions compared" }));
    expect(posts[0].body).toMatchObject({ compare_sessions: true });
    expect(table.getByRole("row", { name: "Win rate 40% 40% –" })).toBeTruthy();
    expect(screen.getByText(/too few to judge: Mid/)).toBeTruthy();
    expect(table.getByRole("row", { name: /Average net R per trade −0.251 −0.251 –/ })).toBeTruthy();
    expect(screen.getByText("No session stood out.")).toBeTruthy();
    await user.click(await button("Trades by entry session"));
    expect(table.getByRole("row", { name: "Trades 40 41 0" })).toBeTruthy();
  });

  it("says which sessions a strategy may trade in", () => {
    const s = { ...config.strategies[0], profiles: ["intraday", "swing"] };
    expect(sessionsText(s)).toBe("All sessions");
    expect(sessionsText({ ...s, allowed_sessions: { intraday: ["opening"], swing: null } })).toBe("Intraday: Opening · Swing: All sessions");
    expect(sessionsText({ ...s, profiles: ["intraday"], allowed_sessions: { intraday: [] } })).toBe("No session");
  });

  it("explains a replay without trades", async () => {
    const run = { ...replay, id: "r2", trades: 0, candles_checked: 1425, signals: 10, signal_trades: 0, not_traded: { "too far from SMA 20": 9 }, rule_passes: { "5m adx rising": 641, "5m plus di rising": 142 } };
    fakeServer({ "/api/replays/r2": { ...run, by_variant: [] } });
    open("replay?id=r2");
    expect(await screen.findByText(/red candles in entry hours, 10 signals, 0 trades/)).toBeTruthy();
    expect(screen.getByText(/9 × too far from SMA 20/)).toBeTruthy();
    const rules = within(screen.getByRole("region", { name: "Trend rules", hidden: true })).getAllByRole("row", { hidden: true });
    expect(rules[1].textContent).toContain("plus di rising14210%"); // strictest first
  });

  it("filters by strategy and compares them", async () => {
    const group = { trades: 3, sample_warning: true, expectancy_net_r: 1 };
    const { asked } = fakeServer({ "/api/config": two, "/api/performance": { ...performance, by_variant: [], by_strategy: [{ ...group, group: "breakout" }, { ...group, group: "MTF_ADX_PULLBACK" }] } });
    open("performance");
    expect(await screen.findByRole("heading", { name: "By strategy" })).toBeTruthy();
    await user.selectOptions(screen.getByLabelText("Strategy"), "breakout");
    await waitFor(() => expect(asked.some((u) => u.startsWith("/api/performance") && u.includes("strategy=breakout"))).toBe(true));
  });
});

describe("setups", () => {
  it("draws a traded setup with its pair, levels and events", async () => {
    const { asked } = fakeServer({ "/api/replays": { items: [replay] }, "/api/replays/r1": { ...replay, by_variant: [], index_points: true },
      "/api/setups": { items: [setup], total: 1, limit: 25, offset: 0 } });
    open("replay?id=r1");
    expect(await screen.findByText(/An index can't be bought/)).toBeTruthy();
    await user.click(await button("2026-12-16 09:42"));
    const d = await dialog();
    expect(d.getByRole("img", { name: /Range 98.00 to 102.00, confirmed 09:42. Bought at 102.05 \(09:43\), stop 98.00, target 110.15, out at 98.00/ })).toBeTruthy();
    for (const text of ["Low, stop 98.00", "Range high 102.00", "Entry 102.05", "Exit 98.00"]) expect(d.getByText(text)).toBeTruthy();
    expect(d.getByText("Green red")).toBeTruthy();
    expect(d.getByText(/points$/)).toBeTruthy();
    expect(d.queryByText(/₹/)).toBeNull();
    expect(d.getByText(/09:44:00: Stop-loss hit at 98.00/)).toBeTruthy();
    await user.click(d.getByRole("button", { name: "Table" }));
    expect(d.getAllByRole("row")).toHaveLength(setup.details.candles.length + 1);
    expect(asked.some((url) => url.startsWith("/api/setups?run=r1"))).toBe(true);
  });

  it("gives the reason when a setup wasn't traded", async () => {
    const rejected = { ...setup, outcome: "SETUP_REJECTED", reasons: ["RANGE_TOO_LARGE"], details: { ...setup.details, trade: {} } };
    fakeServer({ "/api/replays": { items: [replay] }, "/api/replays/r1": { ...replay, by_variant: [] },
      "/api/setups": { items: [rejected], total: 1, limit: 25, offset: 0 } });
    open("replay?id=r1");
    expect(await screen.findByText("Range too large")).toBeTruthy();
    await user.click(await button("2026-12-16 09:42"));
    expect((await dialog()).getByRole("img", { name: /No trade/ })).toBeTruthy();
  });

  it("shows the state, range and daily limit on the live page", async () => {
    const { trade: _t, events: _e, candles: _c, ...current } = setup.details;
    const base = { trades_today: 0, max_trades: 1, losses_in_a_row: 0, locked: "", timeframe: "1m", contract: null, current: null, last: null };
    const row = (token: number, symbol: string, x: { state: string }) => ({ token, symbol, ltp: 100, in_position: false, candles: {}, setup: { ...base, ...x } });
    fakeServer({ "/api/state": () => live({ strategies: { "traffic_light:intraday": { profile: "intraday", timeframes: { PULLBACK: "1m", EXECUTION: "1m" },
      monitored: 2, active_setups: 1, stocks: [], shadow: {}, watched: [
        row(1, "ABC", { state: "WAITING_FOR_BREAKOUT", ...{ current } }),
        row(2, "XYZ", { state: "DAILY_LOCKED", ...{ locked: "DAILY_TRADE_LIMIT", trades_today: 1, last: { outcome: "STOP_LOSS_HIT", reason: "", at: "2026-12-16T09:44:00+05:30" } } })] } } }),
      "/api/setups": { items: [], total: 0, limit: 25, offset: 0 } });
    open("live");
    expect(await screen.findByText("Waiting for the break")).toBeTruthy();
    expect(screen.getByText(/98.00 to 102.00, buy from 102.05, sell from 97.95/)).toBeTruthy();
    expect(screen.getByText("Done for today")).toBeTruthy();
    expect(screen.getByText("1 of 1")).toBeTruthy();
    expect(screen.getByText(/Last: stop-loss hit 09:44/)).toBeTruthy();
    expect(screen.getByText("1m candles", { selector: "p" })).toBeTruthy();
  });

  it("doesn't name one config entry when several share a journal id", () => {
    const entry = { ...config.strategies[0], id: "traffic-light" };
    const two = { ...config, strategies: [{ ...entry, name: "tl_nifty" }, { ...entry, name: "tl_reliance" }] };
    expect(strategyName("traffic-light", two)).toBe("Traffic light");
    expect(strategyName("traffic-light", { ...two, strategies: two.strategies.slice(0, 1) })).toBe("Tl nifty");
  });

  it("keeps price labels apart", () => {
    expect(spread([50, 52, 10])).toEqual([50, 64, 10]);
  });
});

describe("opportunities", () => {
  it("shows chances, sizes and reasons, and never a direction", async () => {
    fakeServer({ "/api/opportunity": opportunity() });
    open("opportunities");
    expect(await screen.findByText("2026-12-16, prices until 11:15")).toBeTruthy();
    expect(screen.getByLabelText(/^INFY: 25%\. Volume; quiet last 5 days/)).toBeTruthy();
    expect(screen.getByLabelText(/^INFY: 0\.60%/)).toBeTruthy();
    expect(screen.getByText(/isn't a trade signal/)).toBeTruthy();
    expect(screen.getByText(/Archived on 17 December 2026/)).toBeTruthy();
    expect(screen.getByText(/NEWCO/)).toBeTruthy();
    expect(screen.queryByText("Really moved")).toBeNull();
    expect((await button("13:15") as HTMLButtonElement).disabled).toBe(true);
    await user.click(await button("09:45"));
    expect(await screen.findByText("Really moved")).toBeTruthy();
    expect(screen.getByText("1 of 1")).toBeTruthy();
  });

  it("scans the chosen stocks and follows the progress", async () => {
    const { posts } = fakeServer({ "/api/opportunity": (body: unknown) =>
      body ? opportunity({ status: "running", progress: { done: 1, total: 3 }, result: null }) : opportunity({ status: "idle", result: null }) });
    open("opportunities");
    await user.selectOptions(await screen.findByLabelText("Stocks"), "own");
    await user.type(await screen.findByLabelText(/NSE names/), "lt, sbin");
    await user.click(await button("Scan now"));
    expect(await screen.findByText(/Loading prices, 1 of 3/)).toBeTruthy();
    expect(posts).toMatchObject([{ path: "/api/opportunity", body: { symbols: ["lt", "sbin"] } }]);
  });

  it("scans all F&O stocks unless told otherwise", async () => {
    const { posts } = fakeServer({ "/api/opportunity": (body: unknown) =>
      opportunity({ status: body ? "running" : "idle", progress: body ? { done: 0, total: null } : null, result: null }) });
    open("opportunities");
    await user.click(await button("Scan now"));
    expect(await screen.findByText(/getting the list of stocks/)).toBeTruthy();
    expect(posts[0].body).toEqual({});
  });

  it("shows the first 25 of a long list, finds a stock, and names those without prices", async () => {
    const state = opportunity();
    const one = state.result!.moments[1].readings[1];
    state.result!.moments[1].readings = Array.from({ length: 40 }, (_, i) => ({ ...one, symbol: `S${i + 100}` }));
    state.result!.failed = ["GONE"];
    fakeServer({ "/api/opportunity": state });
    open("opportunities");
    expect(await screen.findByText(/Showing 25 of 40/)).toBeTruthy();
    expect(screen.getByText(/no prices for GONE/)).toBeTruthy();
    expect(screen.queryByLabelText(/^S139: 12%/)).toBeNull();
    await user.type(screen.getByLabelText("Find a stock"), "s139");
    expect(screen.getByLabelText(/^S139: 12%/)).toBeTruthy();
    await user.clear(screen.getByLabelText("Find a stock"));
    await user.click(await button("Show all 40"));
    expect(screen.getByText(/Showing 40 of 40/)).toBeTruthy();
  });

  it("keeps the last result when a scan fails, and says when newer prices are ready", async () => {
    fakeServer({ "/api/opportunity": opportunity({ status: "failed", error: "The Kite login has expired.", available: { date: "2026-12-16", at: "13:15" } }) });
    open("opportunities");
    expect(await screen.findByText("The Kite login has expired.")).toBeTruthy();
    expect(screen.getByText(/Prices until 13:15 today should be ready/)).toBeTruthy();
    expect(screen.getByText("2026-12-16, prices until 11:15")).toBeTruthy();
  });

  it("asks for a restart when the running app is older", async () => {
    fakeServer({ "/api/opportunity": new Refusal(404, "not found", "NOT_FOUND") });
    open("opportunities");
    expect(await screen.findByText(/Restart it to use the scanner/)).toBeTruthy();
  });
});

describe("scanners", () => {
  it("creates and saves a scanner with its settings", async () => {
    const { posts } = fakeServer({ "/api/scanners": scanners({ scanners: [], pipelines: [] }), "/api/scanners/save": scanners() });
    open("scanners");
    await user.click(await button("New scanner"));
    await user.clear(screen.getByLabelText("Lowest price"));
    await user.type(screen.getByLabelText("Highest price"), "2500.5");
    await user.type(screen.getByLabelText("Name"), "Affordable");
    await user.click(await button("Save scanner"));
    expect(await screen.findByText("Affordable saved")).toBeTruthy();
    expect(posts).toMatchObject([{ path: "/api/scanners/save", body: { name: "Affordable", kind: "price", params: { min: null, max: 2500.5 } } }]);
    expect(screen.getByText("Price at least ₹100")).toBeTruthy();
  });

  it("runs the selected scanners in the chosen order, without saving", async () => {
    const { posts } = fakeServer({ "/api/scanners": scanners(), "/api/pipelines/run": scanners({ status: "running", progress: { done: 3, total: 219 } }) });
    open("scanners");
    await user.click(await button("Add Not cheap to the pipeline"));
    await user.click(await button("Add Busiest to the pipeline"));
    await user.click(await button("Move Busiest up"));
    await user.click(await button("Run pipeline"));
    expect(posts).toMatchObject([{ path: "/api/pipelines/run", body: { universe: "fno", steps: ["b", "a"] } }]);
  });

  it("runs a pipeline as a past day was at a time of day", async () => {
    const { posts } = fakeServer({ "/api/scanners": scanners(), "/api/pipelines/run": scanners({ status: "running", progress: { done: 3, total: 219 } }) });
    open("scanners");
    await user.click(await button("Add Not cheap to the pipeline"));
    fireEvent.change(screen.getByLabelText("Day (empty: latest)"), { target: { value: "2026-12-09" } });
    fireEvent.change(screen.getByLabelText("Time (empty: end of day, or now)"), { target: { value: "11:07" } });
    await user.click(await button("Run pipeline"));
    expect(posts).toMatchObject([{ path: "/api/pipelines/run", body: { steps: ["a"], date: "2026-12-09", time: "11:07" } }]);
  });

  it("opens a saved pipeline, changes and saves it under its id", async () => {
    const { posts } = fakeServer({ "/api/scanners": scanners(), "/api/pipelines/save": { ...scanners(), saved: { id: "p" } } });
    open("scanners");
    await user.selectOptions(await screen.findByLabelText("Saved pipelines"), "p");
    expect((screen.getByLabelText(/NSE names/) as HTMLInputElement).value).toBe("LT, TCS");
    await user.click(await button("Take Busiest out"));
    await user.click(await button("Save changes"));
    expect(await screen.findByText("Morning saved")).toBeTruthy();
    expect(posts[0].body).toEqual({ id: "p", name: "Morning", universe: "own", symbols: ["LT", "TCS"], steps: ["a"] });
  });

  it("deletes only after confirming, and shows why it can't", async () => {
    const { posts } = fakeServer({ "/api/scanners": scanners(), "/api/scanners/delete": new Refusal(400, "it is used in Morning; remove it there first") });
    open("scanners");
    await user.click(await button("Delete Busiest"));
    expect(posts).toEqual([]);
    await user.click((await dialog()).getByRole("button", { name: "Delete" }));
    expect(await (await dialog()).findByText(/used in Morning/)).toBeTruthy();
  });

  it("shows the stocks left, their values and what was dropped", async () => {
    const passed = [["AAA", 100, 5], ["BBB", 900, 3]].map(([symbol, price, v]) => ({ symbol: symbol as string, price: price as number, values: { a: { value: v as number, text: `v${v}` } } }));
    fakeServer({ "/api/scanners": scanners({ status: "done", result: { name: "Morning", date: "2026-12-17", until: "11:15", scanned_at: "2026-12-17T11:16:00+05:30", stocks: 4, failed: [], passed,
      steps: [{ id: "a", name: "Not cheap", kind: "price", rule: "Price at least ₹100", in: 4, out: 2, dropped: [{ symbol: "CCC", text: "₹50.00" }], unknown: ["NEWCO"] }] } }) });
    open("scanners");
    expect(await screen.findByText("Morning: 2 of 4 stocks")).toBeTruthy();
    expect(screen.getByLabelText(/^Not cheap: 2 stocks left, 2 dropped/)).toBeTruthy();
    expect(screen.getByText(/CCC ₹50.00/)).toBeTruthy();
    expect(screen.getByText(/Not enough prices to judge: NEWCO/)).toBeTruthy();
    const table = within(screen.getByRole("region", { name: "Stocks that passed" }));
    await user.click(table.getByRole("button", { name: "Price" }));
    expect(table.getAllByRole("row")[1].textContent).toContain("BBB");
  });

  it("saves the liquidity scanner with a filter switched off and its own ranking", async () => {
    const { posts } = fakeServer({ "/api/scanners": scanners({ kinds: [liquidityKind], scanners: [], pipelines: [] }), "/api/scanners/save": scanners() });
    open("scanners");
    await user.click(await button("New scanner"));
    expect((screen.getByLabelText(/Lowest traded value/) as HTMLInputElement).value).toBe("50");
    await user.clear(screen.getByLabelText(/Lowest traded value/));
    await user.type(screen.getByLabelText(/Widest bid-ask spread/), "5");
    await user.click(screen.getByLabelText("Only F&O stocks"));
    await user.selectOptions(screen.getByLabelText("Rank by"), "price");
    await user.selectOptions(screen.getByLabelText("Order"), "ascending");
    await user.type(screen.getByLabelText("Name"), "Liquid");
    await user.click(await button("Save scanner"));
    expect(await screen.findByText("Liquid saved")).toBeTruthy();
    expect(posts[0].body).toEqual({ name: "Liquid", kind: "liquidity", params: { min_avg_daily_traded_value_crore: null, max_bid_ask_spread_bps: 5, fno_only: false, rank_by: "price", rank_order: "ascending" } });
  });

  it("opens a scanner saved before a setting existed with that setting's default, so it can be saved again", async () => {
    const kind = { id: "consolidation", title: "Consolidation", about: "", params: [
      { name: "timeframe", label: "Timeframe", default: "1d", min: null, max: null, whole: false, optional: false, flag: false,
        choices: [["15m", "15 minutes"], ["1h", "1 hour"], ["1d", "Daily"]] as [string, string][] },
      { name: "min_sessions", label: "Shortest consolidation", default: 8, min: 2, max: 250, whole: true, optional: false, flag: false, choices: [] }] };
    const old = { id: "c", name: "Ranges", kind: "consolidation", params: { min_sessions: 7 }, rule: "", problem: null };
    const { posts } = fakeServer({ "/api/scanners": scanners({ kinds: [kind], scanners: [old], pipelines: [] }), "/api/scanners/save": scanners() });
    open("scanners");
    await user.click(await button("Edit Ranges"));
    expect((screen.getByLabelText("Timeframe") as HTMLSelectElement).value).toBe("1d");
    expect((screen.getByLabelText("Shortest consolidation") as HTMLInputElement).value).toBe("7");
    await user.selectOptions(screen.getByLabelText("Timeframe"), "1h");
    await user.click(await button("Save scanner"));
    await waitFor(() => expect(posts[0].body).toMatchObject({ kind: "consolidation", params: { timeframe: "1h", min_sessions: 7 } }));
  });

  it("shows passed and rejected stocks of the liquidity scanner, the reasons and what was missing", async () => {
    const records = [liquid("ZED"), liquid("AAA", { avg_traded_value: 6e8 }),
      liquid("THIN", { passed: false, reasons: [{ code: "VOLUME_BELOW_MIN", text: "500 shares a day are fewer than 1,00,000" }, { code: "PRICE_BELOW_MIN", text: "Price too low" }] }),
      liquid("NEWCO", { passed: false, avg_traded_value: null, avg_volume: null, observations: 4, reasons: [{ code: "INSUFFICIENT_HISTORY", text: "Only 4 of 20 days are complete" }], data: { price: "ok", history: "insufficient", fno: "ok", quote: "not_requested" } })];
    const passed = ["ZED", "AAA"].map((symbol) => ({ symbol, price: 200, values: { l: { value: 1, text: "₹60 cr" } } }));
    fakeServer({ "/api/scanners": scanners({ status: "done", result: { name: null, date: "2026-12-17", until: "15:30", scanned_at: "2026-12-17T16:00:00+05:30", stocks: 4, failed: [], passed,
      steps: [{ id: "l", name: "Liquid", kind: "liquidity", rule: "", in: 4, out: 2, dropped: [], unknown: [], records, warnings: ["Fewer than 20 complete days: NEWCO."] }] } }) });
    open("scanners");
    const left = within(await screen.findByRole("region", { name: "Stocks that passed" }));
    expect(left.getAllByRole("row")[1].textContent).toContain("ZED"); // the ranking of the run, not the alphabet
    expect(screen.getByText("Fewer than 20 complete days: NEWCO.")).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "Liquid: Passed" })).getByText("₹60.0 cr")).toBeTruthy();
    expect(screen.queryByText("Spread")).toBeNull();
    await user.click(await button("Rejected (2)"));
    expect(screen.getByText("500 shares a day are fewer than 1,00,000; Price too low")).toBeTruthy();
    await user.click(await button("Missing data (1)"));
    expect(within(screen.getByRole("region", { name: "Liquid: Missing data" })).getAllByText("4 of 20 days")).toHaveLength(1);
  });

  it("shows the consolidation scanner's signals, why the others failed, and the estimated volume inside the range", async () => {
    const records = [consolidated("ABC"),
      consolidated("FAR", { passed: false, distance_atr: 1.4, proximity: "Highly extended", reasons: [{ code: "EXTENDED", text: "1.40 ATR from the level, more than 0.5" }] }),
      consolidated("FLAT", { passed: false, signal: null, signal_type: null, status: "Consolidation detected", alignment: null, reasons: [{ code: "NO_SIGNAL", text: "No breakout or sweep yet" }] })];
    fakeServer({ "/api/scanners": scanners({ status: "done", result: { name: null, date: "2026-12-17", until: "15:30", scanned_at: "2026-12-17T16:00:00+05:30", stocks: 3, failed: [],
      passed: [{ symbol: "ABC", price: 1012, values: { c: { value: 0.35, text: "Bullish Breakout" } } }],
      steps: [{ id: "c", name: "Ranges", kind: "consolidation", rule: "", in: 3, out: 1, dropped: [], unknown: [], records, warnings: [] }] } }) });
    open("scanners");
    const passed = within(await screen.findByRole("region", { name: "Ranges: Passed" }));
    expect(passed.getByText("0.35 ATR")).toBeTruthy();
    expect(passed.getByText("+12.5 (Moderate Bullish)")).toBeTruthy();
    expect(passed.getByText("17 Dec 2026")).toBeTruthy();
    await user.click(passed.getByRole("button", { name: /ABC/ }));
    expect(screen.getByText("56% bullish", { exact: false })).toBeTruthy();
    expect(screen.getByText("50% of volume, pressure +20.0")).toBeTruthy();
    expect(screen.getByText("1.80x the 20-candle average")).toBeTruthy();
    await user.click(await button("Other signals (1)"));
    expect(screen.getByText("1.40 ATR from the level, more than 0.5")).toBeTruthy();
    await user.click(await button("No signal (1)"));
    expect(within(screen.getByRole("region", { name: "Ranges: No signal" })).getByText("Consolidation detected")).toBeTruthy();
  });
});
