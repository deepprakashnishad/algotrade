import { clock, day } from "../format";
import type { Alert } from "../types";
import { Badge, Empty, type Tone } from "./ui";

const LEVEL: Record<Alert["level"], [Tone, string]> = {
  INFO: ["info", "Info"], WARNING: ["warning", "Warning"], CRITICAL: ["critical", "Critical"],
};

export function AlertList({ alerts, limit }: { alerts: Alert[]; limit?: number }) {
  const rows = alerts.map((a, i) => ({ ...a, i })).sort((a, b) => (b.at ?? "").localeCompare(a.at ?? "") || b.i - a.i).slice(0, limit);
  if (!rows.length) return <Empty>No alerts since the app started.</Empty>;
  return (
    <ul className="alerts">
      {rows.map((a) => {
        const [tone, text] = LEVEL[a.level] ?? ["neutral", a.level];
        return (
          <li key={a.i}>
            <time dateTime={a.at ?? undefined} title={day(a.at)}>{clock(a.at, true)}</time>
            <Badge tone={tone}>{text}</Badge>
            <div><strong>{a.title}</strong>{a.detail && <p>{a.detail}</p>}</div>
          </li>
        );
      })}
    </ul>
  );
}
