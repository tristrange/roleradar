import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { Appearance, Destination } from "../types";
import { Harbour } from "../design/Harbour";
import { Icon } from "../design/Icon";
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
 *     bottom navigation, full-screen content. Live search, Operations,
 *     Career profile (while the M07B workspace is bound) and Appearance live
 *     in the reachable More menu with full keyboard access.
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
  /**
   * M07B task 07: when true, the Applications and Career profile destinations
   * render in the navigation (Applications beside Saved; Career profile in the
   * More group/menu). The host sets this only while the application workspace
   * binding is present — absent/false means unbound and NO application
   * controls render (no dead controls).
   */
  showApplicationNav?: boolean;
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

// --- Shared Copenhagen icons and illustration -----------------------------

function IconCompass() {
  return <Icon name="compass" size={24} />;
}

function IconSparkle() {
  return <Icon name="sparkle" size={24} />;
}

function IconBookmark() {
  return <Icon name="bookmark" size={24} />;
}

function IconRadio() {
  return <Icon name="radio" size={24} />;
}

function IconGauge() {
  return <Icon name="gauge" size={24} />;
}

function IconBriefcase() {
  return <Icon name="briefcase" size={24} />;
}

function IconSettings() {
  return <Icon name="settings" size={24} />;
}

function IconMore() {
  return <Icon name="more" size={24} />;
}

/** RoleRadar brand mark from the shared icon foundation. */
function BrandMark() {
  return (
    <span className="rr-ws-brandmark" aria-hidden="true">
      <Icon name="radar" size={32} />
    </span>
  );
}

/** Decorative shared harbour illustration for the phone masthead. */
function HarbourScene() {
  return <Harbour className="rr-ws-harbour" />;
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
    label: "Saved",
    shortLabel: "Saved",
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

// M07B task 07: application workspace destinations. Rendered only while the
// host binds the workspace (showApplicationNav); Applications is a primary
// destination (bottom navigation on phone), Career profile is the
// lower-frequency destination and lives in the More group/menu everywhere.
const APPLICATIONS_ITEM: NavItem = {
  dest: "applications",
  label: "Applications",
  icon: IconBriefcase,
  hint: "your private application drafts and submitted applications",
};

const PROFILE_ITEM: NavItem = {
  dest: "profile",
  label: "Career profile",
  icon: IconSettings,
  hint: "your private career profile and evidence (owner-authored, never provider content)",
};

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
  showApplicationNav = false,
}: WorkspaceShellProps) {
  // Breakpoint tracking: only the active variant renders in the DOM.
  // Desktop is the fallback when matchMedia is unavailable (jsdom/tests).
  const isDesktop = useMediaQuery("(min-width: 1151px)", true);
  const isPhone = useMediaQuery("(max-width: 780px)", false);
  const isTablet = !isDesktop && !isPhone;

  const [moreOpen, setMoreOpen] = useState(false);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);
  // Two distinct triggers can open the More menu on phone: the masthead
  // button and the bottom-navigation button. Each needs its own ref so the
  // outside-click handler recognises both, and the opener is remembered for
  // focus restoration on Escape.
  const mastheadMoreRef = useRef<HTMLButtonElement | null>(null);
  const bottomnavMoreRef = useRef<HTMLButtonElement | null>(null);
  const moreOpenerRef = useRef<HTMLButtonElement | null>(null);

  const isActive = useCallback((d: Destination) => dest === d, [dest]);
  // M07B: the More trigger is current when a More-group destination is active
  // (Career profile joins Live/Operations while the workspace is bound).
  const moreActive =
    dest === "live" || dest === "ops" || (showApplicationNav && dest === "profile");
  // M07B: conditional destination lists — identical to the pre-M07B lists
  // while unbound, so no application control renders without the binding.
  const mainItems = showApplicationNav ? [...MAIN_ITEMS, APPLICATIONS_ITEM] : MAIN_ITEMS;
  const moreItems = showApplicationNav ? [PROFILE_ITEM, ...MORE_ITEMS] : MORE_ITEMS;
  const allItems = showApplicationNav
    ? [...DISCOVER_ITEMS, ...mainItems, ...moreItems]
    : ALL_ITEMS;

  const toggleMore = useCallback((opener: HTMLButtonElement | null) => {
    setMoreOpen((v) => {
      if (!v && opener) moreOpenerRef.current = opener;
      return !v;
    });
  }, []);

  // Close the More menu on Escape and restore focus to the trigger that
  // opened it.
  useEffect(() => {
    if (!moreOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setMoreOpen(false);
        moreOpenerRef.current?.focus();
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

  // Close the More menu when clicking outside of it. Both trigger buttons
  // are recognised so tapping either one toggles the menu instead of being
  // treated as an outside click.
  useEffect(() => {
    if (!moreOpen) return;
    const onPointer = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      const inMenu = moreMenuRef.current?.contains(target) ?? false;
      const inMastheadTrigger = mastheadMoreRef.current?.contains(target) ?? false;
      const inBottomnavTrigger = bottomnavMoreRef.current?.contains(target) ?? false;
      if (!inMenu && !inMastheadTrigger && !inBottomnavTrigger) {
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
            ref={mastheadMoreRef}
            className="rr-ws-masthead-more"
            aria-expanded={moreOpen}
            aria-controls="rr-ws-more-menu"
            aria-label="More destinations and settings"
            onClick={() => toggleMore(mastheadMoreRef.current)}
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
              {mainItems.map((item) => (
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
                {moreItems.map((item) => (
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
              {allItems.map((item) => (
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
          {mainItems.map((item) => (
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
            ref={bottomnavMoreRef}
            className="rr-ws-navlink rr-ws-navlink-bottomnav"
            aria-expanded={moreOpen}
            aria-controls="rr-ws-more-menu"
            aria-current={moreActive ? "page" : undefined}
            onClick={() => toggleMore(bottomnavMoreRef.current)}
          >
            <span className="rr-ws-navlink-icon">
              <IconMore />
            </span>
            <span className="rr-ws-navlink-label">More</span>
          </button>
        </nav>
      )}

      {/* Phone More menu: Career profile (when bound), Live search, Operations, Appearance */}
      {isPhone && moreOpen && (
        <div className="rr-ws-more-menu" id="rr-ws-more-menu" ref={moreMenuRef} role="menu" aria-label="More">
          {moreItems.map((item) => (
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
