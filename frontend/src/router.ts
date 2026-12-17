import { useSyncExternalStore } from "react";
import type { Params } from "./api";
import { query } from "./api";

// Hash routes keep filters in the address, so Back, reload and links work without server support.
export const href = (page: string, params: Params = {}) => `#/${page}${query(params)}`;

export function navigate(page: string, params: Params = {}, replace = false) {
  const target = href(page, params);
  if (replace) {
    history.replaceState(null, "", target);
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  } else {
    location.hash = target;
  }
}

const subscribe = (f: () => void) => {
  window.addEventListener("hashchange", f);
  return () => window.removeEventListener("hashchange", f);
};

export function useRoute(): { page: string; params: Record<string, string> } {
  const hash = useSyncExternalStore(subscribe, () => location.hash);
  const [path, search = ""] = hash.replace(/^#\/?/, "").split("?");
  return { page: path || "overview", params: Object.fromEntries(new URLSearchParams(search)) };
}
