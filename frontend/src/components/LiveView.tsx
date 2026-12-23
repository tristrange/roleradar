import { LiveLookupPanel } from "./LiveLookupPanel";
import "../secondary/secondary.css";

/**
 * M05D Live search destination: one labelled workspace for the explicit,
 * transient provider actions — employer-board lookups (Veo, Inpay) and the
 * Careers Denmark keyword search. It shares the retained catalog's row
 * presentation but stays clearly separate: no canonical IDs, no catalog
 * detail routes, no blended feed. Navigation clearing, expiry and the
 * provider action gates are unchanged; mounting or navigation makes zero
 * provider POSTs — only an explicit action dispatches.
 *
 * Copenhagen redesign (Task 08): the secondary screens use the approved
 * Copenhagen visual language (rr- prefixed tokens, DM Sans/Lora, warm paper
 * cards) scoped to frontend/src/secondary/secondary.css. When both live
 * allowlists are unmounted or empty, a clear unavailable state replaces the
 * phantom workspace — no action buttons, a useful path back to Browse.
 */
export function LiveView({ params }: { params: URLSearchParams }) {
  return (
    <main className="content live-view rr-secondary">
      <h2 className="rr-secondary-header">Live search</h2>
      <p className="rr-secondary-sub">
        Explicit, transient provider lookups — separate from the retained catalog on Browse / For
        You. Nothing is fetched until you press an action: typing, filtering, sorting, expanding a
        row, clearing and navigating never send provider requests. Results live only in this
        page&apos;s memory — never in the URL, browser storage or the catalog — and expire 15
        minutes after the action starts (also on wake and back/forward-cache restore).
      </p>
      <LiveLookupPanel params={params} />
    </main>
  );
}
