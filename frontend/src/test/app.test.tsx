import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { config, fakeServer, live, open, Refusal, replay } from "./fake";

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

  const breakout = { name: "breakout", id: "breakout", version: "1", profiles: ["intraday", "swing"], single_timeframe: true, has_variants: false,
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

  it("explains a replay without trades", async () => {
    const run = { ...replay, id: "r2", trades: 0, candles_checked: 1425, signals: 10, signal_trades: 0, not_traded: { "too far from SMA 20": 9 } };
    fakeServer({ "/api/replays/r2": { ...run, by_variant: [] } });
    open("replay?id=r2");
    expect(await screen.findByText(/red candles in entry hours, 10 signals, 0 trades/)).toBeTruthy();
    expect(screen.getByText(/9 × too far from SMA 20/)).toBeTruthy();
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
