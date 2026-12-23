import { useEffect, useState } from "react";

/**
 * Copenhagen layout breakpoint: phone at 780px and below (compact split at
 * 781-1150px, desktop above 1150px). The phone layout swaps the inline
 * filter disclosure for the accessible filter sheet.
 *
 * Defaults to false (desktop) when `matchMedia` is unavailable — e.g. jsdom
 * — so tests and non-browser renders keep the inline filter controls. Phone
 * tests stub `window.matchMedia` before rendering.
 */
export const PHONE_QUERY = "(max-width: 780px)";

export function usePhoneLayout(): boolean {
  const [phone, setPhone] = useState<boolean>(
    () => typeof window.matchMedia === "function" && window.matchMedia(PHONE_QUERY).matches,
  );
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia(PHONE_QUERY);
    const onChange = (event: MediaQueryListEvent) => setPhone(event.matches);
    setPhone(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return phone;
}
