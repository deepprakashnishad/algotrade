import { keepPreviousData, useQuery } from "@tanstack/react-query";
import type { Config, LiveState, OpportunityState, Performance, ReplayDetail, ReplayRun, ScannersState, Session, SetupPage, TradeDetail, TradePage } from "./types";

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly code: string) {
    super(message);
  }
}

export type Params = Record<string, string | number | undefined>;

export function query(params: Params): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new ApiError("AlgoTrade is not responding. Is it still running?", 0, "OFFLINE");
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new ApiError(body?.error ?? `Request failed (${response.status})`, response.status, body?.code ?? "ERROR");
  }
  return body as T;
}

let session: Promise<Session> | null = null;

export function getSession(fresh = false): Promise<Session> {
  if (fresh || !session) {
    session = request<Session>("/api/session");
    session.catch(() => (session = null));
  }
  return session;
}

export async function post<T>(path: string, body: object = {}): Promise<T> {
  const send = async (fresh: boolean) => {
    const { token } = await getSession(fresh);
    return request<T>(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-AlgoTrade-Token": token },
      body: JSON.stringify(body),
    });
  };
  try {
    return await send(false);
  } catch (e) {
    // The token changes when the app restarts. A 403 means nothing was done, so one retry is safe.
    if (e instanceof ApiError && e.status === 403) return send(true);
    throw e;
  }
}

export const isActive = (run: Pick<ReplayRun, "status">) => run.status === "queued" || run.status === "running";

export const useSession = () => useQuery({ queryKey: ["session"], queryFn: () => getSession(true), refetchInterval: 30_000 });

export const useLive = () =>
  useQuery({ queryKey: ["state"], queryFn: () => request<LiveState>("/api/state"), refetchInterval: 2_000 });

export const useConfig = () =>
  useQuery({ queryKey: ["config"], queryFn: () => request<Config>("/api/config"), staleTime: 60_000 });

export const useTrades = (params: Params, enabled = true) =>
  useQuery({
    enabled,
    queryKey: ["trades", params],
    queryFn: () => request<TradePage>(`/api/trades${query(params)}`),
    placeholderData: keepPreviousData,
    refetchInterval: params.run ? false : 10_000,
  });

export const useTrade = (id: string, run?: string) =>
  useQuery({
    queryKey: ["trade", id, run],
    queryFn: () => request<TradeDetail>(`/api/trades/${encodeURIComponent(id)}${query({ run })}`),
  });

export const useSetups = (params: Params) =>
  useQuery({
    queryKey: ["setups", params],
    queryFn: () => request<SetupPage>(`/api/setups${query(params)}`),
    placeholderData: keepPreviousData,
    refetchInterval: params.run ? false : 10_000,
  });

export const usePerformance = (params: Params, enabled = true) =>
  useQuery({
    enabled,
    queryKey: ["performance", params],
    queryFn: () => request<Performance>(`/api/performance${query(params)}`),
    placeholderData: keepPreviousData,
    refetchInterval: params.run ? false : 15_000,
  });

export const useReplays = () =>
  useQuery({
    queryKey: ["replays"],
    queryFn: () => request<{ items: ReplayRun[] }>("/api/replays").then((r) => r.items),
    refetchInterval: (q) => (q.state.data?.some(isActive) ? 2_000 : 30_000),
  });

export const useReplay = (id: string) =>
  useQuery({
    queryKey: ["replay", id],
    queryFn: () => request<ReplayDetail>(`/api/replays/${encodeURIComponent(id)}`),
    refetchInterval: (q) => (q.state.data && isActive(q.state.data) ? 2_000 : false),
  });

export const useOpportunity = () =>
  useQuery({
    queryKey: ["opportunity"],
    queryFn: () => request<OpportunityState>("/api/opportunity"),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 1_000 : 30_000),
  });

export const useScanners = () =>
  useQuery({
    queryKey: ["scanners"],
    queryFn: () => request<ScannersState>("/api/scanners"),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 1_000 : 30_000),
  });

export const useReports = () =>
  useQuery({
    queryKey: ["reports"],
    queryFn: () => request<{ items: { name: string; filename: string }[] }>("/api/reports").then((r) => r.items),
    staleTime: Infinity,
  });
