import type { ReactNode } from "react";

/**
 * Locally drawn SVG icon set for the Copenhagen visual foundation.
 * All icons are stroke-based, 24x24 viewBox, currentColor, no baked-in text.
 * Named export: Icon. Props: name (string union), size?: number, className?: string.
 */

export type IconName =
  | "radar"
  | "compass"
  | "bookmark"
  | "briefcase"
  | "search"
  | "filters"
  | "focus"
  | "back"
  | "next"
  | "close"
  | "check"
  | "info"
  | "pin"
  | "globe"
  | "external"
  | "hide"
  | "more"
  | "down"
  | "sort"
  | "undo"
  | "settings"
  | "sparkle"
  | "radio"
  | "gauge";

export interface IconProps {
  name: IconName;
  size?: number;
  className?: string;
}

const PATHS: Record<IconName, ReactNode> = {
  radar: (
    <>
      <circle cx="12" cy="12" r="9" />
      <circle cx="12" cy="12" r="5" />
      <circle cx="12" cy="12" r="1" fill="currentColor" stroke="none" />
      <path d="M12 12 L19 5" />
    </>
  ),
  compass: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M15.5 8.5 L13 13 L8.5 15.5 L11 11 Z" fill="currentColor" stroke="none" />
    </>
  ),
  bookmark: <path d="M6 3 H18 V21 L12 16 L6 21 Z" />,
  briefcase: (
    <>
      <rect x="3" y="7" width="18" height="13" rx="2" />
      <path d="M8 7 V5 a2 2 0 0 1 2-2 h4 a2 2 0 0 1 2 2 v2" />
      <path d="M3 12 H21" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="7" />
      <path d="M21 21 L16 16" />
    </>
  ),
  filters: (
    <>
      <path d="M4 6 H20" />
      <path d="M7 12 H17" />
      <path d="M10 18 H14" />
    </>
  ),
  focus: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 2 V6" />
      <path d="M12 18 V22" />
      <path d="M2 12 H6" />
      <path d="M18 12 H22" />
    </>
  ),
  back: <path d="M15 5 L8 12 L15 19" />,
  next: <path d="M9 5 L16 12 L9 19" />,
  close: (
    <>
      <path d="M6 6 L18 18" />
      <path d="M18 6 L6 18" />
    </>
  ),
  check: <path d="M4 12 L10 18 L20 6" />,
  info: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11 V16" />
      <circle cx="12" cy="8" r="0.5" fill="currentColor" stroke="none" />
    </>
  ),
  pin: (
    <>
      <path d="M12 21 C12 21 5 14.5 5 9.5 a7 7 0 0 1 14 0 C19 14.5 12 21 12 21 Z" />
      <circle cx="12" cy="9.5" r="2.5" />
    </>
  ),
  globe: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M3 12 H21" />
      <path d="M12 3 a15 15 0 0 1 0 18" />
      <path d="M12 3 a15 15 0 0 0 0 18" />
    </>
  ),
  external: (
    <>
      <path d="M14 4 H20 V10" />
      <path d="M20 4 L11 13" />
      <path d="M19 13 V19 a1 1 0 0 1-1 1 H5 a1 1 0 0 1-1-1 V6 a1 1 0 0 1 1-1 H11" />
    </>
  ),
  hide: (
    <>
      <path d="M3 3 L21 21" />
      <path d="M10.5 5.1 A9 9 0 0 1 12 5 c7 0 10 7 10 7 a18 18 0 0 1-3 3.9 M6.6 6.6 A16 16 0 0 0 2 12 c0 0 3 7 10 7 a9 9 0 0 0 4-.9" />
      <path d="M9.9 9.9 a3 3 0 0 0 4.2 4.2" />
    </>
  ),
  more: (
    <>
      <circle cx="5" cy="12" r="1.5" fill="currentColor" stroke="none" />
      <circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none" />
      <circle cx="19" cy="12" r="1.5" fill="currentColor" stroke="none" />
    </>
  ),
  down: <path d="M6 9 L12 15 L18 9" />,
  sort: (
    <>
      <path d="M7 4 V20" />
      <path d="M4 17 L7 20 L10 17" />
      <path d="M17 20 V4" />
      <path d="M14 7 L17 4 L20 7" />
    </>
  ),
  undo: (
    <>
      <path d="M9 14 L4 9 L9 4" />
      <path d="M4 9 H15 a5 5 0 0 1 0 10 h-3" />
    </>
  ),
  sparkle: (
    <>
      <path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1" />
      <circle cx="12" cy="12" r="3.2" />
    </>
  ),
  radio: (
    <>
      <circle cx="12" cy="12" r="2" fill="currentColor" stroke="none" />
      <path d="M7.8 16.2a6 6 0 0 1 0-8.4M16.2 7.8a6 6 0 0 1 0 8.4M4.9 19.1a10 10 0 0 1 0-14.2M19.1 4.9a10 10 0 0 1 0 14.2" />
    </>
  ),
  gauge: (
    <>
      <path d="M4 14a8 8 0 1 1 16 0" />
      <path d="M12 14l4-4" />
      <circle cx="12" cy="14" r="1.4" fill="currentColor" stroke="none" />
    </>
  ),
  settings: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 2 V5 M12 19 V22 M2 12 H5 M19 12 H22 M4.9 4.9 L7 7 M17 17 L19.1 19.1 M4.9 19.1 L7 17 M17 7 L19.1 4.9" />
    </>
  ),
};

export function Icon({ name, size = 20, className }: IconProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
    >
      {PATHS[name]}
    </svg>
  );
}
