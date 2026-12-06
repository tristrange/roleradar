import { LiveLookupPanel } from "./LiveLookupPanel";

/**
 * M05D Live search destination: one labelled workspace for the explicit,
 * transient provider actions — employer-board lookups (Veo, Inpay) and the
 * Careers Denmark keyword search. It shares the retained catalog's row
 * presentation but stays clearly separate: no canonical IDs, no catalog
 * detail routes, no blended feed. Navigation clearing, expiry and the
 * provider action gates are unchanged; mounting or navigation makes zero
 * provider POSTs — only an explicit action dispatches.
 */
export function LiveView({ params }: { params: URLSearchParams }) {
  return (
    <main className="content live-view">
      <h2 className="section-title">Live search</h2>
      <p className="live-intro">
        Explicit, transient provider lookups — a separate workspace from the retained catalog on
        Browse / For You. Nothing is fetched until you press an action: typing, filtering, sorting,
        expanding a row, clearing and navigating never send provider requests. Results live only in
        this page&apos;s memory — never in the URL, browser storage or the catalog — and expire 15
        minutes after the action starts (also on wake and back/forward-cache restore).
      </p>
      <LiveLookupPanel params={params} />
    </main>
  );
}
