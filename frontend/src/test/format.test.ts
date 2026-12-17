import { expect, it } from "vitest";
import { bins, ticks } from "../components/charts";
import { clock, countdown, daysAgo, duration, num, r, rupees, words } from "../format";
import { condition } from "../labels";
import { settingName } from "../pages/Settings";

it("shows signs, missing values and rounding to zero", () => {
  expect([rupees(1234.5), rupees(-3), rupees(0), rupees(null)]).toEqual(["+₹1,234.50", "−₹3.00", "₹0.00", "–"]);
  expect([r(-0.001), r(2), r(undefined), num(NaN)]).toEqual(["0.00 R", "+2.00 R", "–", "–"]);
});

it("shows times as the server wrote them", () => {
  expect(clock("2026-12-17T15:10:05+05:30")).toBe("15:10");
  expect(countdown("2026-12-17T13:00:00+05:30", "2026-12-17T15:10:00+05:30")).toBe("2 h 10 min");
  expect(countdown("2026-12-17T15:11:00+05:30", "2026-12-17T15:10:00+05:30")).toBeNull();
  expect([duration(40), duration(600), duration(3 * 86400 + 7200)]).toEqual(["40 s", "10 min", "3 d 2 h"]);
  expect(daysAgo(1, new Date(2026, 0, 1))).toBe("2025-12-31");
});

it("turns codes into words", () => {
  expect([words("TARGET_5R"), words("long-term"), words("")]).toEqual(["Target 5R", "Long term", "–"]);
  expect(condition("2m_plus_di_rising")).toBe("2m +DI rising");
  expect(condition("15m_something_new", { TREND: "1d", PULLBACK: "1h", EXECUTION: "15m" })).toBe("1d Something new");
  expect([settingName("c_min_range_atr"), settingName("entry_timeout_s")]).toEqual(["C min range ATR", "Entry timeout, seconds"]);
});

it("scales axes around zero", () => {
  expect(ticks(-7.2, 0)).toEqual([-8, -6, -4, -2, 0]);
  expect(ticks(0, 0)).toHaveLength(2);
  for (const [lo, hi] of [[-0.03, 0.2], [1, 130], [-12, 4]]) {
    const t = ticks(lo, hi);
    expect(t[0]).toBeLessThanOrEqual(Math.min(lo, 0));
    expect(t[t.length - 1]).toBeGreaterThanOrEqual(hi);
    expect(t).toContain(0);
  }
});

it("counts every trade in one bin", () => {
  const b = bins([-9, -5, -0.5, 0, 0.99, 5, 40]);
  expect(b.map((x) => x.count)).toEqual([1, 1, 0, 0, 0, 1, 2, 0, 0, 0, 0, 2]);
});
