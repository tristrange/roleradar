import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { Appearance, Destination } from "../types";
import "./workspace.css";

/**
 * Task 02 — Copenhagen responsive workspace shell.
 *
 * Three responsive layouts from one component, switched at the breakpoints:
 *   - Desktop  >1150px: forest-green sidebar navigation, main area hosts the
 *     list and (via the detail-pane integration point) one adjacent nonmodal
 *     detail region as a sibling.
 *   - Tablet   781–1150px: navigation moves to a top bar; the split workspace
 *     is preserved in compact form.
 *   - Phone    <=780px: compact illustrated masthead, stable safe-area-aware
 *     bottom navigation, full-screen content. Live search, Operations and
 *     Appearance live in the reachable More menu with full keyboard access.
 *
 * Only the active breakpoint's chrome renders in the DOM (driven by
 * useMediaQuery), so assistive technology and tests see exactly one
 * navigation landmark. CSS media queries handle the visual layout within
 * each variant.
 *
 * The shell owns ONLY the app chrome and root layout. Discovery controls
 * stay in DiscoveryView; the integrator wires the detail pane variant and
 * Focus mode through the `detailMode` / `detailPane` props below.
 *
 * Integration point for the nonmodal detail (Task 03+):
 *   detailMode="panel" + detailPane=<node> renders the pane as a sibling of
 *   the list on desktop/tablet. The list is never made inert in panel mode —
 *   inert is the App's concern and applies only to the modal variant.
 */

// --- Detail mode integration contract ----------------------------------------

/** "modal" (default): the existing focus-trapped JobDetail overlay.
 *  "panel": a nonmodal detail region rendered as a sibling of the list. */
export type DetailMode = "modal" | "panel";

export interface WorkspaceShellProps {
  /** Currently active destination (parsed from the URL by App). */
  dest: Destination;
  /** Builds the href for a destination, preserving current query state. */
  hrefFor: (d: Destination) => string;
  /** Navigate to a destination (pushes history, resets page/selection). */
  onNavigate: (d: Destination) => void;
  /** Current appearance preference. */
  appearance: Appearance;
  /** Appearance change handler (persists the validated enum). */
  onAppearanceChange: (a: Appearance) => void;
  /**
   * Integration point: "modal" keeps the existing overlay detail;
   * "panel" renders `detailPane` as a nonmodal sibling of the list on
   * desktop/tablet. Defaults to "modal" until integration supplies the
   * detail variant.
   */
  detailMode?: DetailMode;
  /** Nonmodal detail content, rendered beside the list when detailMode is
   *  "panel" and the viewport is desktop/tablet. */
  detailPane?: ReactNode;
  /** The active destination view (DiscoveryView, ReviewView, …). */
  children: ReactNode;
}

// --- useMediaQuery (workspace-local; hooks.ts stays untouched) ----------------

/**
 * Tracks a CSS media query. When `window.matchMedia` is unavailable (jsdom,
 * very old browsers) the `fallback` value is used — desktop for the shell so
 * tests and no-matchMedia environments see the full sidebar navigation.
 */
function useMediaQuery(query: string, fallback: boolean): boolean {
  const [matches, setMatches] = useState<boolean>(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return fallback;
    }
    return window.matchMedia(query).matches;
  });

  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const mql = window.matchMedia(query);
    const onChange = (e: MediaQueryListEvent) => setMatches(e.matches);
    setMatches(mql.matches);
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }, [query]);

  return matches;
}

// --- Inline SVG icons (minimal, shell-local — not a separate icon system) ---

function IconCompass() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="m15.5 8.5-2 5-5 2 2-5z" fill="currentColor" stroke="none" />
    </svg>
  );
}

function IconSparkle() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1" />
      <circle cx="12" cy="12" r="3.2" />
    </svg>
  );
}

function IconBookmark() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M6 4h12v17l-6-4-6 4z" />
    </svg>
  );
}

function IconRadio() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="2" fill="currentColor" stroke="none" />
      <path d="M7.8 16.2a6 6 0 0 1 0-8.4M16.2 7.8a6 6 0 0 1 0 8.4M4.9 19.1a10 10 0 0 1 0-14.2M19.1 4.9a10 10 0 0 1 0 14.2" />
    </svg>
  );
}

function IconGauge() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M4 14a8 8 0 1 1 16 0" />
      <path d="M12 14l4-4" />
      <circle cx="12" cy="14" r="1.4" fill="currentColor" stroke="none" />
    </svg>
  );
}

function IconMore() {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <circle cx="5" cy="12" r="1.8" />
      <circle cx="12" cy="12" r="1.8" />
      <circle cx="19" cy="12" r="1.8" />
    </svg>
  );
}

/** RoleRadar brand mark: a stylised radar sweep. */
function BrandMark() {
  return (
    <span className="rr-ws-brandmark" aria-hidden="true">
      <svg viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
        <circle cx="16" cy="16" r="13" />
        <circle cx="16" cy="16" r="8" opacity={0.55} />
        <circle cx="16" cy="16" r="3" fill="currentColor" stroke="none" />
        <path d="M16 16 25.5 6.5" />
        <circle cx="25.5" cy="6.5" r="1.6" fill="currentColor" stroke="none" />
      </svg>
    </span>
  );
}

/** Copenhagen harbour illustration for the phone masthead, from the approved
 *  reference assets (harbour.svg). Decorative only. */
function HarbourScene() {
  return (
    <svg viewBox="0 0 450 175" preserveAspectRatio="xMidYMax slice" aria-hidden="true" focusable="false">
      <circle cx="318" cy="65" r="52" fill="#ffce78" />
      <path fill="#96b8a8" d="M0 125v-40h57V70h75V48h8l6-43 7 43h8v36h20V63h52v29h140V74h67v51Z" />
      <g transform="translate(24 0)">
        <g transform="translate(0 62)">
          <path fill="#d88f5c" d="M0 0l19-16L38 0v64H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5zM6 55h5v9h-5zM17 55h5v9h-5zM28 55h5v9h-5z" />
        </g>
        <g transform="translate(38 49)">
          <path fill="#b45737" d="M0 0l19-16L38 0v77H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5zM6 55h5v9h-5zM17 55h5v9h-5zM28 55h5v9h-5z" />
        </g>
        <g transform="translate(76 74)">
          <path fill="#f5cd80" d="M0 0l19-16L38 0v52H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
        <g transform="translate(114 65)">
          <path fill="#e5b9a2" d="M0 0l19-16L38 0v61H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
        <g transform="translate(152 54)">
          <path fill="#84a494" d="M0 0l19-16L38 0v72H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5zM6 55h5v9h-5zM17 55h5v9h-5zM28 55h5v9h-5z" />
        </g>
        <g transform="translate(190 78)">
          <path fill="#d88f5c" d="M0 0l19-16L38 0v48H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
        <g transform="translate(228 71)">
          <path fill="#b45737" d="M0 0l19-16L38 0v55H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
        <g transform="translate(266 53)">
          <path fill="#f5cd80" d="M0 0l19-16L38 0v73H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5zM6 55h5v9h-5zM17 55h5v9h-5zM28 55h5v9h-5z" />
        </g>
        <g transform="translate(304 66)">
          <path fill="#e5b9a2" d="M0 0l19-16L38 0v60H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
        <g transform="translate(342 84)">
          <path fill="#84a494" d="M0 0l19-16L38 0v42H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5z" />
        </g>
        <g transform="translate(380 74)">
          <path fill="#d88f5c" d="M0 0l19-16L38 0v52H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
      </g>
      <path fill="#4e8279" d="M0 124h450v51H0z" />
      <path stroke="#acd1bc" strokeWidth={3} d="M15 138h75m-51 9h70m122-13h42m42 5h97m-219 20h103m84 3h54M9 162h37" />
      <path fill="#194b46" d="M94 139h112l-13 13h-86z" />
      <path stroke="#173e39" strokeWidth={2} d="M159 136V44" />
      <path fill="#fff9e6" d="M155 51v81H99zm8 23 35 58h-35z" />
      <path fill="none" stroke="#254e42" strokeWidth={2} d="M200 25q8-2 12 5 2-8 12-9m4 18q6-2 10 3 2-6 9-7" />
    </svg>
  );
}

// --- Navigation model ---------------------------------------------------------

interface NavItem {
  dest: Destination;
  label: string;
  /** Bottom-nav label can differ (shorter) from the sidebar label. */
  shortLabel?: string;
  icon: () => ReactNode;
  hint: string;
}

const DISCOVER_ITEMS: NavItem[] = [
  {
    dest: "browse",
    label: "Browse",
    shortLabel: "Discover",
    icon: IconCompass,
    hint: "the full discoverable catalog, newest first (bare URL)",
  },
  {
    dest: "foryou",
    label: "For You",
    icon: IconSparkle,
    hint: "Combined scope in deterministic relevance order (your private profile, read-time only)",
  },
];

const MAIN_ITEMS: NavItem[] = [
  {
    dest: "review",
    label: "Review",
    shortLabel: "Review",
    icon: IconBookmark,
    hint: "your saved, dismissed and conflicting vacancies (personal decisions, ADR 0008)",
  },
];

const MORE_ITEMS: NavItem[] = [
  {
    dest: "live",
    label: "Live search",
    shortLabel: "Live",
    icon: IconRadio,
    hint: "explicit, transient provider lookups — nothing is saved",
  },
  {
    dest: "ops",
    label: "Operations",
    shortLabel: "Ops",
    icon: IconGauge,
    hint: "catalog inventory, ingestion runs, source health and retention diagnostics",
  },
];

const ALL_ITEMS: NavItem[] = [...DISCOVER_ITEMS, ...MAIN_ITEMS, ...MORE_ITEMS];

// --- Small presentational pieces ----------------------------------------------

function NavLink({
  item,
  active,
  href,
  onNavigate,
  variant,
  sub = false,
}: {
  item: NavItem;
  active: boolean;
  href: string;
  onNavigate: (d: Destination) => void;
  variant: "sidebar" | "topbar" | "bottomnav" | "more";
  sub?: boolean;
}) {
  const Icon = item.icon;
  const label = variant === "bottomnav" ? (item.shortLabel ?? item.label) : item.label;
  return (
    <a
      href={href}
      className={`rr-ws-navlink rr-ws-navlink-${variant}${sub ? " rr-ws-navlink-sub" : ""}`}
      aria-current={active ? "page" : undefined}
      title={item.hint}
      onClick={(e) => {
        e.preventDefault();
        onNavigate(item.dest);
      }}
    >
      <span className="rr-ws-navlink-icon">
        <Icon />
      </span>
      <span className="rr-ws-navlink-label">{label}</span>
    </a>
  );
}

function AppearanceControl({
  appearance,
  onAppearanceChange,
}: {
  appearance: Appearance;
  onAppearanceChange: (a: Appearance) => void;
}) {
  return (
    <label className="rr-ws-appearance">
      <span>Appearance</span>
      <select
        aria-label="Appearance"
        value={appearance}
        onChange={(e) => onAppearanceChange(e.target.value as Appearance)}
      >
        <option value="system">System</option>
        <option value="light">Light</option>
        <option value="dark">Dark</option>
      </select>
    </label>
  );
}

// --- The shell -----------------------------------------------------------------

export function WorkspaceShell({
  dest,
  hrefFor,
  onNavigate,
  appearance,
  onAppearanceChange,
  detailMode = "modal",
  detailPane,
  children,
}: WorkspaceShellProps) {
  // Breakpoint tracking: only the active variant renders in the DOM.
  // Desktop is the fallback when matchMedia is unavailable (jsdom/tests).
  const isDesktop = useMediaQuery("(min-width: 1151px)", true);
  const isPhone = useMediaQuery("(max-width: 780px)", false);
  const isTablet = !isDesktop && !isPhone;

  const [moreOpen, setMoreOpen] = useState(false);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);
  const moreButtonRef = useRef<HTMLButtonElement | null>(null);

  const isActive = useCallback((d: Destination) => dest === d, [dest]);
  const moreActive = dest === "live" || dest === "ops";

  // Close the More menu on Escape and restore focus to its button.
  useEffect(() => {
    if (!moreOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setMoreOpen(false);
        moreButtonRef.current?.focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [moreOpen]);

  // Close the More menu when navigating away.
  const navigate = useCallback(
    (d: Destination) => {
      setMoreOpen(false);
      onNavigate(d);
    },
    [onNavigate],
  );

  // Close the More menu when clicking outside of it.
  useEffect(() => {
    if (!moreOpen) return;
    const onPointer = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (
        moreMenuRef.current &&
        target &&
        !moreMenuRef.current.contains(target) &&
        moreButtonRef.current &&
        !moreButtonRef.current.contains(target)
      ) {
        setMoreOpen(false);
      }
    };
    document.addEventListener("pointerdown", onPointer);
    return () => document.removeEventListener("pointerdown", onPointer);
  }, [moreOpen]);

  // Reset the More menu when switching breakpoints.
  useEffect(() => {
    setMoreOpen(false);
  }, [isDesktop, isPhone]);

  const showPanel = detailMode === "panel" && detailPane != null && !isPhone;

  return (
    <div className="rr-ws">
      <a href="#rr-ws-content" className="rr-ws-skip">
        Skip to content
      </a>

      {/* Phone masthead: compact, illustrated, safe-area aware */}
      {isPhone && (
        <header className="rr-ws-masthead">
          <div className="rr-ws-masthead-brand">
            <BrandMark />
            <span>RoleRadar</span>
          </div>
          <div className="rr-ws-masthead-scene">
            <HarbourScene />
          </div>
          <button
            type="button"
            ref={moreButtonRef}
            className="rr-ws-masthead-more"
            aria-expanded={moreOpen}
            aria-controls="rr-ws-more-menu"
            aria-label="More destinations and settings"
            onClick={() => setMoreOpen((v) => !v)}
          >
            <IconMore />
          </button>
        </header>
      )}

      <div className="rr-ws-body">
        {/* Desktop sidebar navigation (>1150px) */}
        {isDesktop && (
          <nav className="rr-ws-sidebar" aria-label="Destinations">
            <div className="rr-ws-sidebar-brand">
              <BrandMark />
              <div>
                <div className="rr-ws-sidebar-title">RoleRadar</div>
                <div className="rr-ws-sidebar-subtitle">Private job search · local catalog</div>
              </div>
            </div>

            <div className="rr-ws-sidebar-nav">
              <div className="rr-ws-sidebar-group-label" id="rr-ws-group-discover">
                Discover
              </div>
              <div role="group" aria-labelledby="rr-ws-group-discover">
                {DISCOVER_ITEMS.map((item) => (
                  <NavLink
                    key={item.dest}
                    item={item}
                    active={isActive(item.dest)}
                    href={hrefFor(item.dest)}
                    onNavigate={navigate}
                    variant="sidebar"
                    sub
                  />
                ))}
              </div>
              {MAIN_ITEMS.map((item) => (
                <NavLink
                  key={item.dest}
                  item={item}
                  active={isActive(item.dest)}
                  href={hrefFor(item.dest)}
                  onNavigate={navigate}
                  variant="sidebar"
                />
              ))}
              <div className="rr-ws-sidebar-group-label" id="rr-ws-group-more">
                More
              </div>
              <div role="group" aria-labelledby="rr-ws-group-more">
                {MORE_ITEMS.map((item) => (
                  <NavLink
                    key={item.dest}
                    item={item}
                    active={isActive(item.dest)}
                    href={hrefFor(item.dest)}
                    onNavigate={navigate}
                    variant="sidebar"
                  />
                ))}
              </div>
            </div>

            <div className="rr-ws-sidebar-bottom">
              <AppearanceControl appearance={appearance} onAppearanceChange={onAppearanceChange} />
            </div>
          </nav>
        )}

        {/* Tablet top bar (781–1150px) */}
        {isTablet && (
          <header className="rr-ws-topbar">
            <div className="rr-ws-topbar-brand">
              <BrandMark />
              <span>RoleRadar</span>
            </div>
            <nav className="rr-ws-topbar-nav" aria-label="Destinations">
              {ALL_ITEMS.map((item) => (
                <NavLink
                  key={item.dest}
                  item={item}
                  active={isActive(item.dest)}
                  href={hrefFor(item.dest)}
                  onNavigate={navigate}
                  variant="topbar"
                />
              ))}
            </nav>
            <AppearanceControl appearance={appearance} onAppearanceChange={onAppearanceChange} />
          </header>
        )}

        {/* Main region: list content, plus the integration-point detail pane */}
        <div className={showPanel ? "rr-ws-main rr-ws-main-split" : "rr-ws-main"}>
          <div className="rr-ws-content" id="rr-ws-content" tabIndex={-1}>
            {children}
          </div>
          {showPanel && (
            <aside className="rr-ws-detail-pane" aria-label="Vacancy detail">
              {detailPane}
            </aside>
          )}
        </div>
      </div>

      {/* Phone bottom navigation (<=780px) */}
      {isPhone && (
        <nav className="rr-ws-bottomnav" aria-label="Destinations">
          {DISCOVER_ITEMS.map((item) => (
            <NavLink
              key={item.dest}
              item={item}
              active={isActive(item.dest)}
              href={hrefFor(item.dest)}
              onNavigate={navigate}
              variant="bottomnav"
            />
          ))}
          {MAIN_ITEMS.map((item) => (
            <NavLink
              key={item.dest}
              item={item}
              active={isActive(item.dest)}
              href={hrefFor(item.dest)}
              onNavigate={navigate}
              variant="bottomnav"
            />
          ))}
          <button
            type="button"
            ref={moreButtonRef}
            className="rr-ws-navlink rr-ws-navlink-bottomnav"
            aria-expanded={moreOpen}
            aria-controls="rr-ws-more-menu"
            aria-current={moreActive ? "page" : undefined}
            onClick={() => setMoreOpen((v) => !v)}
          >
            <span className="rr-ws-navlink-icon">
              <IconMore />
            </span>
            <span className="rr-ws-navlink-label">More</span>
          </button>
        </nav>
      )}

      {/* Phone More menu: Live search, Operations, Appearance */}
      {isPhone && moreOpen && (
        <div className="rr-ws-more-menu" id="rr-ws-more-menu" ref={moreMenuRef} role="menu" aria-label="More">
          {MORE_ITEMS.map((item) => (
            <NavLink
              key={item.dest}
              item={item}
              active={isActive(item.dest)}
              href={hrefFor(item.dest)}
              onNavigate={navigate}
              variant="more"
            />
          ))}
          <AppearanceControl appearance={appearance} onAppearanceChange={onAppearanceChange} />
        </div>
      )}
    </div>
  );
}
