# Set up private RoleRadar on your Mac and iPhone

This guide describes the M09 private deployment (ADR 0009). The M09A.1
implementation is in place behind runtime configuration; use this guide only
after the relevant implementation is reviewed and you approve each activation.
The `ops/host.sh` commands and the private app settings below are the
interface. Activation (Tailscale Serve, the installed client, live sources)
remains an explicit owner decision at each step.

## Prepare the Mac

1. Record your current PostgreSQL database, Compose project, named volume, Alembic revision, and previous RoleRadar release. Keep the existing database so saved and dismissed vacancies follow you to the phone. Check that the release's backup and source-use rules cover your actual sources before making a copy.
2. Prepare the reviewed RoleRadar release. Follow [DEVELOPMENT](DEVELOPMENT.md#run-locally) for locked Python and frontend dependencies and the build. Set the private database and app config outside the checkout. Use a separate disposable PostgreSQL database with synthetic records for the first check. Verify `127.0.0.1:5432` and `127.0.0.1:8000` before enabling Serve. Use the release instructions to inspect and apply any migration explicitly to the intended database.
3. Enable **Start Docker Desktop when you sign in to your computer** for automatic operation. Install Tailscale on the Mac and iPhone only after approval. Reuse an up-to-date supported Mac client if installed, or use Tailscale's Standalone variant. Use the CLI supplied with that variant. Sign in with your owner account on both devices, and authorize only your personal endpoints. Keep Tailscale connected on the Mac. [Docker Desktop settings](https://docs.docker.com/desktop/settings-and-maintenance/settings/) · [Mac client variants](https://tailscale.com/docs/concepts/macos-variants) · [Tailscale CLI on macOS](https://tailscale.com/docs/reference/tailscale-cli?tab=macos)
4. Install the required executables with Homebrew on the Apple Silicon Mac (default prefix `/opt/homebrew`): `uv`, Docker Desktop's `docker` CLI, `libpq` (provides `psql` and `pg_isready`), and a Python 3.11+ (the release's own `.venv/bin/python` is used when present). The LaunchAgents do **not** inherit your interactive shell's PATH: the rendered plists carry an explicit `PATH` (`/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`), and `ops/web-wrapper.sh` / `ops/host.sh` / `ops/scheduler.sh` resolve `uv`, Python, Docker, the PostgreSQL client tools, `tailscale` and `launchctl` to absolute validated paths. Pin them explicitly in `~/.config/roleradar/host.env` with `ROLERADAR_UV_BIN`, `ROLERADAR_PYTHON_BIN`, `ROLERADAR_DOCKER_BIN`, `ROLERADAR_PSQL_BIN`, `ROLERADAR_PG_ISREADY_BIN`, `ROLERADAR_TAILSCALE_BIN`, `ROLERADAR_LAUNCHCTL_BIN` (and `ROLERADAR_OPEN_BIN` / `ROLERADAR_CURL_BIN`) when they live somewhere else; a missing required executable fails with a clear `blocked:` message naming the variable instead of a silent PATH lookup.
4. Check MagicDNS and enable HTTPS certificates for the tailnet. Pick a neutral machine name and record the full `https://<machine>.<tailnet>.ts.net` origin. The hostname becomes public certificate metadata. Use the same exact URL on Mac and phone. [MagicDNS](https://tailscale.com/docs/features/magicdns) · [Tailscale HTTPS](https://tailscale.com/docs/how-to/set-up-https-certificates)

## Review tailnet access

Use a personal tailnet you administer. Enable device approval and review existing devices, shares, grants, ACLs, and Funnel eligibility before saving the policy. Save the previous version privately. Replace any blanket allowance to this Mac and `tcp:443`, including a default allow-all rule. Grants and ACLs add together. A narrow grant cannot cancel a broader one. Keep other necessary grants scoped to their intended destination or use a dedicated personal tailnet if the existing policy cannot be narrowed safely. [Device approval](https://tailscale.com/docs/features/access-control/device-management/device-approval) · [Grants](https://tailscale.com/docs/reference/syntax/grants) · [Policy tests](https://tailscale.com/docs/reference/syntax/policy-file#tests)

The following synthetic example is a policy fragment. Replace the addresses with the actual Tailscale addresses of your devices. Include exact aliases and equivalent policy tests for both address families when in use, or verify exclusion for the unlisted family. A node replacement can change its addresses. Review the selectors before reauthorizing it. The Mac alias in `src` supports the host owner's use of the same HTTPS origin. Confirm that use in the device check.

```json
{
  "hosts": {
    "rr-mac": "100.64.0.10",
    "rr-iphone": "100.64.0.11",
    "rr-unapproved": "100.64.0.12"
  },
  "grants": [
    {"src": ["rr-iphone", "rr-mac"], "dst": ["rr-mac"], "ip": ["tcp:443"]}
  ],
  "tests": [
    {"src": "rr-iphone", "proto": "tcp", "accept": ["rr-mac:443"], "deny": ["rr-mac:8000", "rr-mac:5432"]},
    {"src": "rr-unapproved", "proto": "tcp", "deny": ["rr-mac:443", "rr-mac:8000", "rr-mac:5432"]}
  ]
}
```

Run the tests and approve the effective device list and policy before routing RoleRadar. Remove any share and Funnel permission affecting RoleRadar, and verify that no router port forwarding or public reverse proxy applies. If you lose a device, revoke it in Tailscale, remove its selectors, and repeat the negative test. If the account is compromised, take the Serve mapping down while you regain control.

## Enable the private origin for a synthetic check

1. In the reviewed release set the app's private deployment settings in the git-ignored `config.toml` under `[api]`: `deployment_mode = "tailscale-serve"`, the exact `private_origin` (`https://<machine>.<tailnet>.ts.net`, implicit port 443) and the exact `tailscale_owner_login`. Omitting them selects `local`; invalid shapes, partial private configuration, or private settings in `local` mode are config errors at startup. Prepare the built frontend, disposable database and stub provider transport. Keep the regular scheduler stopped.
2. Confirm port 443 is available for this mapping. Stop any previous app server and start one instance with the private configuration with the existing CLI from the release directory. The private config file in this example points to the disposable database. In private mode `serve` refuses to start unless it binds exactly `127.0.0.1`, the database DSN is loopback, and `frontend/dist` (with `index.html`) exists; it runs one worker with proxy headers disabled and no URL access logs. The deployment default stays `127.0.0.1:8000`. While it runs, `GET http://127.0.0.1:8000/ready` (loopback) answers `ready` with the release and schema revision, or 503 `unavailable` while the database check fails; `/health` stays process-only.

   ```sh
   uv run --locked python -m roleradar --config /path/to/private-test.toml serve \
     --host 127.0.0.1 --port 8000 --static-dir frontend/dist
   ```

   Behind the boundary the app itself requires, on every request, a loopback socket peer, one `Host` equal to the configured authority, one `Tailscale-User-Login` equal to the configured owner login, and no `Tailscale-Funnel-Request` marker; review writes and live POSTs additionally require the exact configured `Origin`, same-origin fetch metadata when present, and a ≤ 16 KiB JSON body. Forwarded headers are ignored.

    Configure Serve only after you approve the policy and the synthetic verification. Use the Mac's Tailscale CLI for the exact commands below. If offered, confirm the prompt for Serve and HTTPS. [Serve CLI reference](https://tailscale.com/docs/reference/tailscale-cli/serve)

   ```sh
   tailscale serve --bg --https=443 http://127.0.0.1:8000
   tailscale serve status --json
   ```

3. Confirm one private root mapping to `127.0.0.1:8000` and no public mapping. If the status, target or origin differs, turn the mapping off and review it before proceeding.

## Hold unresolved retained boards out of the private view (optional)

If a retained source's private display is unresolved in the [source register](SOURCES.md), you can keep it out of the first private deployment with an enforceable read-boundary exclusion instead of relying on acquisition being off. Add the deployment-specific namespaces to the git-ignored `config.toml` under `[api]`:

```toml
[api]
deployment_mode = "tailscale-serve"
private_origin = "https://<machine>.<tailnet>.ts.net"
tailscale_owner_login = "<owner-login>"
private_excluded_namespaces = ["<namespace-a>", "<namespace-b>"]   # placeholders only
```

The list is valid only in `tailscale-serve` mode. Startup fails closed on invalid or unknown keys, duplicates, and any namespace that also appears in `[live_lookup]` `allow` or `search_allow`. When set, every vacancy tied to an excluded namespace — directly, through a typed upstream claim or ATS listing or application link from another provider that resolves to that board, or through a closure fact from it — is omitted from all private reads (catalog list, views, filters, ranking, totals, pagination, inspection, detail, direct and aliased handles, summary, ingestion runs, source health) and from Review actions; a mixed-source vacancy is omitted entirely, unaffected records behave normally, and the live board/search actions never list or dispatch an excluded namespace. The database is not touched and the ordinary local view (`local` mode) is unchanged. Remove the key and restart to roll back. See [ADR 0009](decisions/0009-private-mac-deployment.md#enforceable-read-boundary-exclusion-for-unresolved-retained-boards).

## Verify private access before using live data

Approve the test window and a disposable catalog. Record the build and client versions, test path, expected result and observed result. Keep full hostnames, login names, addresses, tokens, screenshots with real content and private policy files out of shared reports.

| Test | Expected result |
| --- | --- |
| Authorized Mac and iPhone on Wi-Fi | Open the exact HTTPS URL in Safari without a certificate warning. Browse and open a synthetic vacancy. Confirm the iPhone is using the tailnet and that the Mac can use the same origin. |
| Authorized iPhone on cellular | Turn off Wi-Fi. Leave Tailscale connected, relaunch Safari, and read the same catalog and decision state. Use the exact URL. |
| Unauthorized access | On cellular, disconnect Tailscale and retry with a fresh navigation. From a tailnet peer outside the grant, try the same origin. Both fail before receiving protected content. With Tailscale off on the local network, verify port 8000 and 5432 are unreachable via the Mac's LAN address. Also check those ports from an authorized tailnet client. Record any unavailable test peer as pending. Do not treat the cellular VPN-off test as proof that the tailnet policy denies a peer. |
| Proxy behavior | Run the released temporary synthetic probe on the installed Mac version (`uv run python -m roleradar probe-private-boundary --url http://127.0.0.1:8000 --origin <placeholder-origin> --login <placeholder-login>` against the disposable-catalog server): it compares raw socket peer, Host, and Origin outcomes for synthetic spoofed identity, duplicate/foreign/underscore variants, Funnel markers, wrong Host, forwarded-header injection, and missing/foreign/exact Origin on a write, and prints only PASS/FAIL plus HTTP status — never bodies. Check that Safari sends exact Origin on private PUT/POST. Verify Serve replaces identity with the actual login and mismatched Host or Origin fails. The automated tests (`tests/test_m09a2_private_gaps.py`, mocked live transports) cover missing, foreign, or duplicate assertions and Funnel cases. Record only match status or synthetic values. Remove the temporary probe before live use. |
| Review mutations | Save, dismiss, restore and Undo synthetic decisions over HTTPS from the phone. Confirm one source of truth on desktop after refresh. Try a stale action after a desktop edit and check it does not overwrite the edit. Verify a rejected cross-origin action makes no changes. |
| Live actions | Perform a board lookup and Careers Denmark search with fixtures. Check explicit submit, cache headers, empty and throttled behavior, navigation and expiry. Confirm only expected accounting changes, and no result or query markers in persistent storage or logs. Confirm denied requests never reach the provider. |

Get owner approval of the source register review and a bounded live smoke before switching to the existing catalog. Repeat the ordinary reads and confirm the same decisions. Use the approved smoke-test budget for one allowlisted board lookup and one bounded Careers Denmark search. Record sanitized counts and applicable cooldowns. Keep scheduler authorization separate. Roll back the mapping on any access or data-handling failure.

## Install RoleRadar on the iPhone

After you approve the private HTTPS deployment, connect Tailscale and open the exact RoleRadar URL in Safari.

1. On iOS 27, tap **Page Menu**, then **Share**. On iOS 26, tap **More**, then **Share**. Safari may show **Share** directly, depending on your tab layout.
2. Tap **Add to Home Screen**. If it is missing, find it under **Edit Actions** at the bottom of the share sheet.
3. Turn on **Open as Web App**, tap **Add**, and open the new RoleRadar icon. Check the icon crop, standalone navigation, light and dark status areas, landscape layout, text zoom, and software keyboard. Repeat a read over cellular with Tailscale connected. Record the device, iOS version, and release used for these checks. [Apple, iOS 27](https://support.apple.com/guide/iphone/open-as-web-app-iphea86e5236/27/ios/27) · [Apple, iOS 26](https://support.apple.com/en-az/guide/iphone/iphea86e5236/26/ios/26)

Use **Close detail** to return to the list from a vacancy. The app preserves structured deep links. Confirm that the back gesture and return from a provider page work on the installed app.

- If the open app shows **RoleRadar is unavailable**, wake the Mac, confirm the owner is signed in, and check Docker, RoleRadar, and Tailscale. Tap **Try again**. If iOS shows its network error on a cold launch, reopen the Home Screen icon after the connection is restored.
- If a review action was interrupted, check the current decision in **Review** when the connection returns. The server may have committed the action before the response was lost.
- If **Reload RoleRadar** appears, use it to load the prepared release. RoleRadar first settles pending writes or rereads Review after an interruption. If the app files still fail to load, reopen the exact HTTPS URL in Safari after connectivity returns.
- Keep the same HTTPS origin across releases. A hostname change requires a new installation. iOS controls when Home Screen icon changes appear. Verify the app release separately from the icon.
- You can optionally use **VPN On Demand** to connect Tailscale for `.ts.net` addresses. Check it on your phone before relying on it. [Tailscale VPN On Demand](https://tailscale.com/docs/features/client/ios-vpn-on-demand?tab=ios)

## Operate and update

| Task | Control after M09A.2 |
| --- | --- |
| Start or check the web app | `ops/host.sh install` registers the web job disarmed; `ops/host.sh start` arms it for login (RunAtLoad + conditional KeepAlive, restart throttle 60 s) and starts one prepared release. Use `ops/host.sh status` to check the launchd state, the actual `127.0.0.1:8000` listener, the startup status (including any `blocked:` reason), the database and schema preflight, and the sanitized Serve status; `ROLERADAR_PROBE_HTTPS=1 ops/host.sh status` additionally samples the authorized HTTPS `/ready` route. An actual HTTPS request checks the phone's path. |
| Start or stop acquisition | The scheduler is authorized separately: review sources, then `ops/scheduler.sh approve` records the approval digest (config + tick/pages, stored owner-only outside the checkout); `ops/scheduler.sh start` verifies it and arms login restart, `stop` disarms while remembering the approval, `revoke` removes it. The running scheduler re-verifies the approval before every pass and fails closed on drift. Start the seven-day observation only after authorization. [Evaluation procedure](milestones/09a.2-automatic-operation.md#seven-day-operational-evaluation) |
| Stop private access | Disable the specific Serve mapping with `tailscale serve --https=443 off` and verify remote denial. Use `ops/host.sh stop` to disarm the web job. Stop the scheduler separately when needed (`ops/scheduler.sh stop`). |
| Update | Review the target release and migrations, prepare the build, verify backups and stop both jobs and any manual writers. Follow the released staged procedure: `ops/host.sh update --release DIR` (add `--allow-serve-off`, `--allow-no-backup`, `--resume-scheduler` only as explicit per-run approvals). It records old/new releases and Alembic heads, quiesces writers, applies reviewed migrations explicitly, verifies the new revision and local `/ready`, then verifies the managed listener itself serves that release and schema. An update failure reports whether shutdown and disk disarming were verified. Restore Serve only after startup, migration and retention checks. Resume approved acquisition explicitly. |
| Recover | `ops/restore.sh run --backup FILE.enc --target-db NAME` restores into an isolated database with all writers off, verifies schema and decisions, replays known removals, re-applies current source policies and runs the retention/purge and replan paths before any read; validate decisions and resume by explicit cutover. Keep the original database until recovery is verified. Backups stay off until `ops/backup.sh approve`; `ops/backup.sh run` then takes one encrypted local dump plus manifest with a rotation window. [Backup and restore](milestones/09a.2-automatic-operation.md#backup-and-restore) |

RoleRadar depends on the Mac being awake, logged in, and connected with dependencies ready. Closing the lid, sleep, logout, and reboot can interrupt it. On power, macOS has a setting to prevent automatic sleep while the display is off. Check how your Mac behaves with its lid closed. Keep your normal login protection. Wake or sign in locally as needed and verify the service on the phone. Neither an installed icon nor a persistent Serve mapping indicates the app is online. [Apple sleep and wake settings](https://support.apple.com/en-ie/guide/mac-help/mchle41a6ccd/mac)

To return to local use, turn off the Serve mapping and verify the URL fails. Stop the private server and select `local` mode. Resume the normal loopback workflow on the same database. Remove only RoleRadar's policy grant if appropriate. Leave unrelated tailnet rules or services in place. Remove the iPhone icon if you no longer use it.
