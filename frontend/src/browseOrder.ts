import { useCallback, useState } from "react";
import type { Order } from "./types";

/**
 * M05C private Browse ordering preference. Only the validated `newest` /
 * `relevance` enum is stored in the loopback origin's localStorage
 * (`roleradar:browse-order`) — never catalog rows, queries or live data.
 * Precedence for Browse is: explicit `order` URL parameter, then this saved
 * preference, then the universal `newest` default. For You always requests
 * relevance and Live search keeps its own transient order, so neither reads
 * this preference. Invalid values or unavailable storage fall back to the
 * universal default (no saved preference).
 */
const STORAGE_KEY = "roleradar:browse-order";
const VALID: readonly Order[] = ["newest", "relevance"];

export function loadBrowseOrder(): Order | null {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    return VALID.includes(raw as Order) ? (raw as Order) : null;
  } catch {
    return null;
  }
}

export function saveBrowseOrder(order: Order): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, order);
  } catch {
    // storage unavailable: the preference simply is not persisted
  }
}

export function clearBrowseOrder(): void {
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // storage unavailable: nothing to clear
  }
}

/** The saved Browse preference (null = universal newest default) plus the
 * deliberate set/reset actions. Changing the active sort never touches this
 * — only an explicit "use as my Browse default" action writes it. */
export function useBrowseOrder(): [Order | null, (o: Order) => void, () => void] {
  const [saved, setSaved] = useState<Order | null>(loadBrowseOrder);

  const set = useCallback((order: Order) => {
    saveBrowseOrder(order);
    setSaved(order);
  }, []);

  const reset = useCallback(() => {
    clearBrowseOrder();
    setSaved(null);
  }, []);

  return [saved, set, reset];
}
