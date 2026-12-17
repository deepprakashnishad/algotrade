import { useLive } from "../api";
import { AlertList } from "../components/AlertList";
import { Loaded, Panel } from "../components/ui";
import { StartHelp } from "./Overview";

export function Alerts() {
  return (
    <>
      <h1>Alerts</h1>
      <Loaded query={useLive()}>{(s) => !s.trading ? <StartHelp /> : (
        <Panel title="Since the app started" note="The last 50. Older ones are in the log."><AlertList alerts={s.alerts ?? []} /></Panel>
      )}</Loaded>
    </>
  );
}
