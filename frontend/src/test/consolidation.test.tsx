import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ConsolidationDetails } from "../components/Consolidation";
import { consolidated } from "./fake";

const user = userEvent.setup();
const records = [
  consolidated("BBB", { confirmation_volume_ratio: 10.2, dominance_score: -13.3, dominance_class: "Moderate bearish", alignment: "Conflicting", distance_atr: 0.2 }),
  consolidated("AAA", { confirmation_volume_ratio: 9.5, alignment: "Neutral", distance_atr: 0.45 }),
  consolidated("CCC", { confirmation_volume_ratio: null, alignment: "Aligned", signal: "bearish_sweep", signal_type: "Bearish liquidity sweep", direction: "Bearish",
    status: "Failed breakout confirmed", provisional: true, penetration_atr: 0.83, close_penetration_atr: null, efficiency: 0.0415, width_atr: 1.28, consolidation_sessions: 10, consolidation_candles: 10 }),
];
const show = () => render(<ConsolidationDetails name="Ranges" records={records} warnings={[]} />);
const symbols = () => within(screen.getByRole("region", { name: "Ranges: Passed" })).getAllByRole("row").slice(1)
  .map((r) => within(r).getAllByRole("cell")[0].textContent!.replace(/[▸▾ ]/g, ""));
const header = (name: RegExp) => screen.getByRole("button", { name });

describe("consolidation results table", () => {
  it("shows each value in its own column, formatted, with a dash where there is none", () => {
    show();
    const row = within(screen.getAllByRole("row")[3]);
    const cells = row.getAllByRole("cell").map((c) => c.textContent);
    expect(cells.slice(1)).toEqual(["Bearish Liquidity Sweep", "Confirmed!Provisional", "17 Dec 2026", "0", "₹1,012.00", "₹1,005.00", "0.35 ATR",
      "10 sessions", "1.28 ATR", "0.0415", "0.83 ATR", "–", "+12.5 (Moderate Bullish)", "✓Aligned"]);
    expect(within(screen.getAllByRole("row")[1]).getByText("−13.3 (Moderate Bearish)")).toBeTruthy();
    expect(within(screen.getAllByRole("row")[1]).getByText("0.40 ATR")).toBeTruthy();  // a breakout's close beyond the level
  });

  it("colours only the signal cell, green for bullish and red for bearish", () => {
    show();
    const bull = screen.getAllByText("Bullish Breakout")[0], bear = screen.getByText("Bearish Liquidity Sweep");
    expect(bull.className).toBe("signal up");
    expect(bear.className).toBe("signal down");
    expect(bull.closest("tr")!.className).toBe("");
  });

  it("sorts by the numbers, keeps missing values last both ways, and orders alignment by meaning", async () => {
    show();
    expect(symbols()).toEqual(["BBB", "AAA", "CCC"]);  // the scanner's order until a column is chosen
    await user.click(header(/Volume ratio/));
    expect(symbols()).toEqual(["BBB", "AAA", "CCC"]);  // 10.2 before 9.5: numbers, not text
    await user.click(header(/Volume ratio/));
    expect(symbols()).toEqual(["AAA", "BBB", "CCC"]);  // still last without a value
    await user.click(header(/Alignment/));
    expect(symbols()).toEqual(["CCC", "AAA", "BBB"]);  // Aligned, Neutral, Conflicting
    await user.click(header(/Volume pressure/));
    expect(symbols()).toEqual(["AAA", "CCC", "BBB"]);  // signed: +12.5 before -13.3
    await user.click(header(/^sweep/));
    expect(symbols()[0]).toBe("CCC");
    await user.click(header(/^breakout/));
    expect(symbols()[2]).toBe("CCC");  // a sweep has no breakout penetration
    expect(screen.getByRole("columnheader", { name: /Penetration/ }).getAttribute("aria-sort")).toBe("descending");
  });

  it("labels intraday candles as candles, with the time of the candle", () => {
    render(<ConsolidationDetails name="Hourly" records={[consolidated("HHH", { timeframe: "1h", unit: "candles", consolidation_candles: 10,
      confirmation_date: "2026-12-17T11:15", signal_age: 1 })]} warnings={[]} />);
    expect(screen.getByText("Hourly: all stocks, 1-hour candles")).toBeTruthy();
    const cells = within(screen.getAllByRole("row")[1]).getAllByRole("cell").map((c) => c.textContent);
    expect(cells).toContain("17 Dec 2026 11:15");
    expect(cells).toContain("10 candles");
  });

  it("remembers the chosen order and can go back to the scanner's", async () => {
    const { unmount } = show();
    await user.click(header(/^Distance/));
    await user.click(header(/^Distance/));
    unmount();
    show();
    expect(symbols()).toEqual(["AAA", "CCC", "BBB"]);
    await user.click(screen.getByRole("button", { name: "Back to the scanner's order" }));
    expect(symbols()).toEqual(["BBB", "AAA", "CCC"]);
    expect(localStorage.getItem("consolidation-sort")).toBeNull();
  });
});
