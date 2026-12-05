import { LiveLookupPanel } from "./LiveLookupPanel";

/**
 * M05B Live search destination: the existing transient live controls are
 * mounted only here. Navigation clearing, expiry and the provider action
 * gates are unchanged; mounting or navigation makes zero provider POSTs —
 * only an explicit button click dispatches.
 */
export function LiveView({ params }: { params: URLSearchParams }) {
  return (
    <main className="content live-view">
      <LiveLookupPanel params={params} />
    </main>
  );
}
