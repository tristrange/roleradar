# M09B iPhone PWA completion report

2026-12-09 · `feat/m09b-iphone-pwa` · reviewed base `2fdcb27`

## Operational verification

| Concern | Independent reproduction on the reviewed base | Follow-up |
| --- | --- | --- |
| Starting a stopped database under Compose drift | Docker Engine 29.10.1 with Compose 5.8.1 recreated a stopped disposable service after only its Compose environment changed. Starting the replacement by full ID under further drift preserved the ID. The disposable container, network and anonymous volume were removed. | Verify the actual container and configured bindings before start, start its full ID, and re-inspect active bindings by that ID. [Docker Compose up behavior](https://docs.docker.com/reference/cli/docker/compose/up/) |
| Managed readiness from status records | The base accepted matching status and release records with a running `sleep` PID and no HTTP listener. | Verify authenticated loopback `/ready` from the process launchd owns and check both release and schema. |
| Failed managed shutdown | A stubbed bootout failed, the cleanup returned success, and the old code sent SIGTERM to an unrelated disposable `sleep` named by the stale PID file. | Require verified unload, drain and disk disarm before success. Let launchd signal its own job. |

The full backend suite on the reviewed base passed 1,151 tests in an isolated Linux runner with PostgreSQL 17. The PostgreSQL test container published no host ports. The browser fixture used a separate disposable PostgreSQL instance and mocked HTTP and MCP transports. No production LaunchAgent, Tailscale Serve route, backup, or acquisition was activated. The owner's catalog and credentials were untouched.

## Browser verification

The production builds were served by FastAPI from `frontend/dist` through the private boundary using synthetic proxy assertions. The second release used a different production build on the same origin. The test database, provider transports, and replacement build were disposable.

| Scenario | Observed |
| --- | --- |
| App shell and phone layout | Chrome 159.0.8154.59 and Playwright WebKit 26.5 exercised 320 × 675, 390 × 844, 844 × 390 and 1440 × 900. All five destinations and detail controls stayed within the viewport. Checked Tab focus, Escape, Close detail, same-document Back and Forward, deep links, original provider links and a mocked external page receiving no Referer. Verified dark first paint with the entry script held, plus live changes to Light, Dark and System. |
| Request and data handling | The private shell, manifest, icon URLs and API responses used the expected cache headers. The manifest had the correct MIME type, stable root identity and scope, and correctly sized opaque PNGs. Service worker registrations, Cache Storage, IndexedDB and session storage were empty after both live actions. Private Browse text stayed in memory. An old `q` URL was scrubbed and local Browse continued to accept `q` in its URL. |
| Actual lifecycle | Native Chrome emitted trusted hidden and visible events during a real tab switch. Delayed readiness held back the old row and the authorized reread excluded it after erasure. Both engines performed ordinary cross-document Back with `persisted = false` under the production cache policy. With temporary cache headers on synthetic GET responses, Chromium performed a genuine `persisted = true` restoration. Its first visible app contained no erased title or old Undo control. WebKit performed a fresh history navigation in both runs. |
| Injected lifecycle and retention | Both engines also exercised scripted hidden, foreground and persisted `pageshow` events. A buffered pre-hide response could not restore erased content. An erased saved vacancy returned as a content-free decision reference. Checked the absolute 15-minute live deadline and a late in-flight live result after discard. |
| Connectivity and provider outcomes | Tested browser offline and online events, cold navigation failure, revoked proxy assertions, an empty authorized read, and a typed provider failure. Stopping disposable PostgreSQL gave live `/ready` 503. Stopping the synthetic FastAPI process gave connection refusal. The open app hid protected content and recovered in both cases. WebKit sent the exact mapped Origin for review and live actions without sending a Referer. |
| Shared decisions and updates | Phone-width and desktop contexts shared saved, dismissed and restored decisions. Undo worked in the active view and concurrent edits produced a visible typed stale-action error. Before-commit and lost-after-commit transport faults produced zero replayed writes. A release changed while a committed response was held. Reload waited for settlement and fresh reads, then showed the saved decision. Missing build assets offered a single explicit recovery action. Startup, recovery and update produced zero implicit provider requests. |

Chromium's diagnostic for the production header path included `MainResourceHasCacheControlNoStore` and `JsNetworkRequestReceivedCacheControlNoStoreResource`. The real Chromium cache restoration used synthetic cache headers only in the verification fixture. The app retained production `no-store` throughout its normal configuration. [Chrome back-forward cache behavior](https://developer.chrome.com/docs/web-platform/bfcache-ccns)

## Synthetic screenshots

[320 px Browse, light](screenshots/09b/browse-320-light.png) · [390 px Browse, dark](screenshots/09b/browse-390-dark.png) · [390 px detail, dark](screenshots/09b/detail-390-dark.png) · [390 px unavailable](screenshots/09b/unavailable-390-light.png) · [1440 px desktop](screenshots/09b/browse-1440-light.png) · [180 px Home Screen icon](../../frontend/public/apple-touch-icon.png)

## Automated verification

- Backend on Python 3.13.14 and PostgreSQL 17.11. Ruff format, Ruff lint and mypy passed. Alembic reached `0008_vacancy_decisions` and a second upgrade succeeded. Pytest passed all 1,155 tests.
- Frontend on Node 26.14.0 and Vite 8.4.1. TypeScript, all 99 Vitest tests and the production build passed.
- Shell syntax passed for all scripts. `plutil` passed for the temporary armed and disarmed web plists and the inert scheduler plist. `git diff --check` passed.

## Owner verification before activation

1. Approve a synthetic private HTTPS run. Check access from the allowed Mac and iPhone and denial for the unapproved client. Verify the existing source-use and deployment gates before using real content.
2. Record the iPhone's model, iOS version and app release. Install from Safari and launch the Home Screen icon. Verify icon crop, standalone navigation, all destinations and a copied structured deep link. Check Close detail, swipe Back and return from a provider link.
3. Check light, dark and System appearance, including the status bar and bottom safe area. Rotate to landscape, enlarge text, and focus the search field with the software keyboard open. Verify the dialog and Undo remain reachable.
4. Save, dismiss, restore and Undo against the synthetic catalog, with desktop rereads and a stale action after a concurrent desktop change. Toggle Wi-Fi and cellular with Tailscale active. Test cold launch, warm disconnect, host stop, database outage and recovery. Confirm there is a single write when a response is interrupted.
5. On Safari and the installed app, suspend and lock/unlock during delayed reads. Cross-document Back, same-document Back/Forward, and outside-link return should show fresh authorized content only. Erase a retained fixture and expire a live result while away, then inspect the first in-app view and the view after recovery. Record any operating-system snapshot separately.
6. Stage a synthetic release on the same origin. Verify the old open app offers the current release, a pending write settles before reload, and recovery issues zero provider requests. Check Home Screen icon refresh separately from the release identifier.

See the [installation guide](../PRIVATE-HOSTING.md#install-roleradar-on-the-iphone).
