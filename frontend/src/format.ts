export const NONE = "–";

type Maybe = number | null | undefined;

const grouped = (digits: number) =>
  new Intl.NumberFormat("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
const formats = [0, 1, 2, 3, 4].map(grouped);

export function num(x: Maybe, digits = 2): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return NONE;
  const s = formats[digits].format(Math.abs(x));
  return x < 0 && Number(x.toFixed(digits)) !== 0 ? `−${s}` : s;
}

/** With an explicit plus sign, so gains and losses never depend on colour. */
export function signed(x: Maybe, digits = 2): string {
  const s = num(x, digits);
  return x && x > 0 && Number(x.toFixed(digits)) !== 0 ? `+${s}` : s;
}

export const rupees = (x: Maybe) => {
  const s = signed(x);
  return s === NONE ? s : s.replace(/^([+−]?)/, "$1₹");
};
export const r = (x: Maybe) => (num(x) === NONE ? NONE : `${signed(x)} R`);
export const pct = (x: Maybe) => (x === null || x === undefined ? NONE : `${num(x * 100, 0)}%`);

/** API times are IST with an offset; show them as written, whatever the browser's time zone. */
export const day = (ts?: string | null) => (ts ? ts.slice(0, 10) : NONE);
export const clock = (ts?: string | null, seconds = false) => (ts ? ts.slice(11, seconds ? 19 : 16) : NONE);
export const dateTime = (ts?: string | null) => (ts ? `${day(ts)} ${clock(ts)}` : NONE);

export function duration(seconds: Maybe): string {
  if (seconds === null || seconds === undefined) return NONE;
  const m = Math.round(seconds / 60);
  if (seconds < 60) return `${Math.round(seconds)} s`;
  if (m < 60) return `${m} min`;
  if (m < 1440) return `${Math.floor(m / 60)} h ${m % 60} min`;
  return `${Math.floor(m / 1440)} d ${Math.floor((m % 1440) / 60)} h`;
}

export function countdown(from?: string, to?: string): string | null {
  if (!from || !to) return null;
  const s = Math.round((Date.parse(to) - Date.parse(from)) / 1000);
  if (s <= 0) return null;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h ? `${h} h ${m} min` : m ? `${m} min` : `${s} s`;
}

/** LOSS_LIMIT -> Loss limit */
export const words = (code?: string | null) =>
  code ? code.replace(/[_-]/g, " ").toLowerCase().replace(/^./, (c) => c.toUpperCase()).replace(/\b(\d)r\b/g, "$1R") : NONE;

export const tone = (x: Maybe) => (!x || Number(x.toFixed(2)) === 0 ? "" : x > 0 ? "gain" : "loss");

export const natural = (a: string, b: string) => a.localeCompare(b, "en", { numeric: true });

/** The calendar day before a YYYY-MM-DD date. */
export const dayBefore = (date: string) => new Date(Date.parse(`${date}T00:00:00Z`) - 86_400_000).toISOString().slice(0, 10);

/** Local calendar date, n days back. */
export function daysAgo(n: number, now = new Date()): string {
  const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - n);
  return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((x) => String(x).padStart(2, "0")).join("-");
}
