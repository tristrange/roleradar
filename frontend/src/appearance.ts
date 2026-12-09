import { useCallback, useEffect, useState } from "react";
import type { Appearance } from "./types";

/**
 * M05B appearance preference (System / Light / Dark). Only the validated
 * enum is stored in the browser (localStorage); the effective theme is applied
 * as a `data-appearance` attribute on <html>, and the CSS tokens resolve
 * System through `prefers-color-scheme`.
 */
const STORAGE_KEY = "roleradar:appearance";
const VALID: readonly Appearance[] = ["system", "light", "dark"];

export function loadAppearance(): Appearance {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    return VALID.includes(raw as Appearance) ? (raw as Appearance) : "system";
  } catch {
    return "system";
  }
}

export function useAppearance(): [Appearance, (a: Appearance) => void] {
  const [appearance, setAppearance] = useState<Appearance>(loadAppearance);

  useEffect(() => {
    const media = window.matchMedia?.("(prefers-color-scheme: dark)");
    const theme = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
    const syncAppearance = () => {
      const dark = appearance === "dark" || (appearance === "system" && media?.matches);
      document.documentElement.dataset.appearance = appearance;
      document.documentElement.style.colorScheme = dark ? "dark" : "light";
      if (theme) theme.content = dark ? "#12161b" : "#f6f5f1";
    };
    syncAppearance();
    if (appearance !== "system") return;
    media?.addEventListener("change", syncAppearance);
    return () => media?.removeEventListener("change", syncAppearance);
  }, [appearance]);

  const set = useCallback((next: Appearance) => {
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // storage unavailable: keep the in-memory choice for this session
    }
    setAppearance(next);
  }, []);

  return [appearance, set];
}
