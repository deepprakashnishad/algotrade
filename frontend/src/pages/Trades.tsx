import { useState } from "react";
import { useReplays, useTrades } from "../api";
import { Filters, Select, useSetFilters, type Values } from "../components/Filters";
import { TradeDrawer, TradeTable } from "../components/Trades";
import { Empty, Loaded, Notice, Panel } from "../components/ui";
import { plural } from "../labels";

const PAGE = 50;

export function Trades({ params }: { params: Values }) {
  const set = useSetFilters("trades", params);
  const [open, setOpen] = useState<string | null>(null);
  const offset = Number(params.offset) || 0;
  const sort = params.sort || "exit_ts";
  const order = params.order || "desc";
  const points = useReplays().data?.find((x) => x.id === params.run)?.index_points;
  const trades = useTrades({ ...params, sort, order, limit: PAGE, offset });
  return (
    <>
      <h1>Trades</h1>
      <Filters params={params} set={set} trades>
        {!params.run && (
          <Select label="Kind" value={params.mode ?? ""} any="All" onChange={(v) => set({ mode: v })}
            options={[["REAL", "Paper and live"], ["SHADOW", "Shadow (hypothetical)"]]} />
        )}
      </Filters>
      {points && <Notice tone="warning">This run followed an index in points, without charges. An index can't be bought, so rupee amounts are points.</Notice>}
      <Loaded query={trades}>{(page) => (
        <Panel title={plural(page.total, "trade")}
          note={page.items.some((t) => t.ambiguous) ? "* One candle touched both the stop and a target; counted against the trade." : undefined}>
          {page.items.length === 0 ? <Empty>No trades match.</Empty> : (
            <TradeTable trades={page.items} sort={sort} order={order} onOpen={setOpen} onSort={(s, o) => set({ sort: s, order: o })} />
          )}
          {(page.total > PAGE || offset > 0) && (
            <nav className="pager" aria-label="Pages">
              <button disabled={offset === 0} onClick={() => set({ offset: String(Math.max(0, offset - PAGE)) })}>Previous</button>
              <span>{page.items.length ? `${page.offset + 1}–${page.offset + page.items.length} of ${page.total}` : `0 of ${page.total}`}</span>
              <button disabled={offset + PAGE >= page.total} onClick={() => set({ offset: String(offset + PAGE) })}>Next</button>
            </nav>
          )}
        </Panel>
      )}</Loaded>
      {open && <TradeDrawer id={open} run={params.run} onClose={() => setOpen(null)} />}
    </>
  );
}
