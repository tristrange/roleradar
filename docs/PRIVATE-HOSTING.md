# Set up private RoleRadar on your Mac and iPhone

This guide describes the M09 private deployment ([ADR 0009](decisions/0009-private-mac-deployment.md)), merged through PR #35. The implementation is in place behind runtime configuration; use this guide only after the relevant implementation is reviewed and you approve each activation. Activation (Tailscale Serve, the installed client, live sources, scheduler, backups) remains an explicit owner decision at each step.

## Prepare the Mac

1. Record your current PostgreSQL database, Compose project, named volume, Alembic revision, and previous RoleRadar release. Keep the existing database so saved and dismissed vacancies follow you to the phone. Check that the release's backup and source-use rules cover your actual sources before making a copy.
2. Prepare the reviewed RoleRadar release. Follow [DEVELOPMENT](DEVELOPMENT.md#run-locally) for locked Python and frontend dependencies and the build. Set the private database and app config outside the checkout. Use a separate disposable PostgreSQL database with synthetic records for the first check. Verify `127.0.0.1:5432` and `127.0.0.1:8000` before enabling Serve.
3. Enable **Start Docker Desktop when you sign in to your computer**. Install Tailscale on the Mac and iPhone only after approval. Sign in with your owner account on both devices, and authorize only your personal endpoints. Keep Tailscale connected on the Mac. [Docker Desktop settings](https://docs.docker.com/desktop/settings-and-maintenance/settings/) · [Mac client variants](https://tailscale.com/docs/concepts/macos-variants)
4. Install required executables with Homebrew (default prefix `/opt/homebrew`): `uv`, Docker Desktop's `docker` CLI, `libpq` (`psql`, `pg_isready`), and Python 3.11+. The LaunchAgents do **not** inherit your interactive shell's PATH; pin explicit paths in `~/.config/roleradar/host.env` with `ROLERADAR_UV_BIN`, `ROLERADAR_PYTHON_BIN`, `ROLERADAR_DOCKER_BIN`, `ROLERADAR_PSQL_BIN`, `ROLERADAR_PG_ISREADY_BIN`, `ROLERADAR_TAILSCALE_BIN`, `ROLERADAR_LAUNCHCTL_BIN` (and `ROLERADAR_OPEN_BIN` / `ROLERADAR_CURL_BIN`) when they live somewhere else. A missing required executable fails with a clear `blocked:` message.
5. Check MagicDNS and enable HTTPS certificates for the tailnet. Pick a neutral machine name and record the full `https://<machine>.<tailnet>.ts.net` origin. The hostname becomes public certificate metadata. Use the same exact URL on Mac and phone. [MagicDNS](https://tailscale.com/docs/features/magicdns) · [Tailscale HTTPS](https://tailscale.com/docs/how-to/set-up-https-certificates)

## Review tailnet access

Use a personal tailnet you administer. Enable device approval and review existing devices, shares, grants, ACLs, and Funnel eligibility before saving the policy. Save the previous version privately. Replace any blanket allowance to this Mac and `tcp:443`, including a default allow-all rule. Grants and ACLs add together — a narrow grant cannot cancel a broader one. [Device approval](https://tailscale.com/docs/features/access-control/device-management/device-approval) · [Grants](https://tailscale.com/docs/reference/syntax/grants) · [Policy tests](https://tailscale.com/docs/reference/syntax/policy-file#tests)

The following synthetic example is a policy fragment. Replace the addresses with the actual Tailscale addresses of your devices.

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

1. In the reviewed release set the app's private deployment settings in the git-ignored `config.toml` under `[api]`:

   ```toml
   [api]
   deployment_mode = "tailscale-serve"
   private_origin = "https://<machine>.<tailnet>.ts.net"
   tailscale_owner_login = "<owner-login>"
   ```

   Omitting them selects `local`; invalid shapes, partial private configuration, or private settings in `local` mode are config errors at startup. Prepare the built frontend, disposable database and stub provider transport. Keep the regular scheduler stopped.

2. Confirm port 443 is available. Stop any previous app server and start one instance with the private configuration:

   ```sh
   uv run --locked python -m roleradar --config /path/to/private-test.toml serve \
     --host 127.0.0.1 --port 8000 --static-dir frontend/dist
   ```

   In private mode `serve` refuses to start unless it binds exactly `127.0.0.1`, the database DSN is loopback, and `frontend/dist` (with `index.html`) exists. While it runs, `GET http://127.0.0.1:8000/ready` answers `ready` with the release and schema revision, or 503 `unavailable`; `/health` stays process-only.

3. Behind the boundary the app requires, on every request, a loopback socket peer, one `Host` equal to the configured authority, one `Tailscale-User-Login` equal to the configured owner login, and no `Tailscale-Funnel-Request` marker. Review writes and live POSTs additionally require the exact configured `Origin`, same-origin fetch metadata when present, and a ≤ 16 KiB JSON body. Forwarded headers are ignored.

4. Configure Serve only after you approve the policy and the synthetic verification:

   ```sh
   tailscale serve --bg --https=443 http://127.0.0.1:8000
   tailscale serve status --json
   ```

5. Confirm one private root mapping to `127.0.0.1:8000` and no public mapping. If the status, target or origin differs, turn the mapping off and review it before proceeding. [Serve CLI reference](https://tailscale.com/docs/reference/tailscale-cli/serve)

## Hold unresolved retained boards out of the private view (optional)

If a retained source's private display is unresolved in the [source register](SOURCES.md), keep it out of the first private deployment with an enforceable read-boundary exclusion (PR #35). Add the deployment-specific namespaces to the git-ignored `config.toml` under `[api]`:

```toml
[api]
deployment_mode = "tailscale-serve"
private_origin = "https://<machine>.<tailnet>.ts.net"
tailscale_owner_login = "<owner-login>"
private_excluded_namespaces = ["<namespace-a>", "<namespace-b>"]   # placeholders only
```

The list is valid only in `tailscale-serve` mode. Startup fails closed on invalid or unknown keys, duplicates, and any namespace that also appears in `[live_lookup]` `allow` or `search_allow`. When set, every vacancy tied to an excluded namespace — directly, through a typed upstream claim or ATS listing/application link, or through a closure fact from it — is omitted from all private reads (catalog list, views, filters, ranking, totals, pagination, inspection, detail, summary, ingestion runs, source health) and from Review actions. The database is not touched and the ordinary local view is unchanged. Remove the key and restart to roll back. See [ADR 0009](decisions/0009-private-mac-deployment.md#enforceable-read-boundary-exclusion-for-unresolved-retained-boards).

## Verify private access before using live data

Approve the test window and a disposable catalog. Record the build and client versions, test path, expected result and observed result. Keep full hostnames, login names, addresses, tokens, screenshots with real content and private policy files out of shared reports.

| Test | Expected result |
| --- | --- |
| Authorized Mac and iPhone on Wi-Fi | Open the exact HTTPS URL in Safari without a certificate warning. Browse and open a synthetic vacancy. |
| Authorized iPhone on cellular | Turn off Wi-Fi. Leave Tailscale connected, relaunch Safari, and read the same catalog and decision state. |
| Unauthorized access | On cellular, disconnect Tailscale and retry. From a tailnet peer outside the grant, try the same origin. Both fail before receiving protected content. Verify ports 8000 and 5432 are unreachable via the Mac's LAN address. |
| Proxy behavior | Run the temporary synthetic probe (`uv run python -m roleradar probe-private-boundary --url http://127.0.0.1:8000 --origin <placeholder-origin> --login <placeholder-login>`) against the disposable-catalog server. It prints only PASS/FAIL plus HTTP status. Remove the probe before live use. |
| Review mutations | Save, dismiss, restore and Undo synthetic decisions over HTTPS from the phone. Confirm one source of truth on desktop after refresh. Verify a rejected cross-origin action makes no changes. |
| Live actions | Perform a board lookup and Careers Denmark search with fixtures. Check explicit submit, cache headers, empty and throttled behavior, navigation and expiry. Confirm denied requests never reach the provider. |

Get owner approval of the source register review and a bounded live smoke before switching to the existing catalog. Roll back the mapping on any access or data-handling failure.

## Install RoleRadar on the iPhone

After you approve the private HTTPS deployment, connect Tailscale and open the exact RoleRadar URL in Safari.

1. Tap **Share**, then **Add to Home Screen**. (On iOS 27: **Page Menu** → **Share**. On iOS 26: **More** → **Share**.)
2. Turn on **Open as Web App**, tap **Add**, and open the new RoleRadar icon.
3. Check the icon crop, standalone navigation, light and dark status areas, landscape layout, text zoom, and software keyboard. Repeat a read over cellular with Tailscale connected. [Apple, iOS 27](https://support.apple.com/guide/iphone/open-as-web-app-iphea86e5236/27/ios/27) · [Apple, iOS 26](https://support.apple.com/en-az/guide/iphone/iphea86e5236/26/ios/26)

Use **Close detail** to return to the list from a vacancy. The app preserves structured deep links.

- If the open app shows **RoleRadar is unavailable**, wake the Mac, confirm the owner is signed in, and check Docker, RoleRadar, and Tailscale. Tap **Try again**.
- If a review action was interrupted, check the current decision in **Review** when the connection returns. The server may have committed the action before the response was lost.
- If **Reload RoleRadar** appears, use it to load the prepared release.
- Keep the same HTTPS origin across releases. A hostname change requires a new installation.
- You can optionally use **VPN On Demand** to connect Tailscale for `.ts.net` addresses. [Tailscale VPN On Demand](https://tailscale.com/docs/features/client/ios-vpn-on-demand?tab=ios)

## Operate and update

| Task | Control |
| --- | --- |
| Start or check the web app | `ops/host.sh install` registers the web job disarmed; `ops/host.sh start` arms it and starts one prepared release. `ops/host.sh status` checks launchd state, the actual `127.0.0.1:8000` listener, startup status, DB + schema preflight, and sanitized Serve status. `ROLERADAR_PROBE_HTTPS=1 ops/host.sh status` additionally samples the authorized HTTPS `/ready` route. |
| Start or stop acquisition | The scheduler is authorized separately: `ops/scheduler.sh approve` records the approval digest; `ops/scheduler.sh start` verifies it and arms login restart; `stop` disarms while remembering the approval; `revoke` removes it. The running scheduler re-verifies the approval before every pass and fails closed on drift. |
| Stop private access | `tailscale serve --https=443 off` and verify remote denial. `ops/host.sh stop` disarms the web job. `ops/scheduler.sh stop` stops the scheduler separately. |
| Update | `ops/host.sh update --release DIR` (add `--allow-serve-off`, `--allow-no-backup`, `--resume-scheduler` only as explicit per-run approvals). Records old/new releases and Alembic heads, quiesces writers, applies reviewed migrations explicitly, verifies the new revision and local `/ready`, then verifies the managed listener itself serves that release and schema. |
| Recover | `ops/restore.sh run --backup FILE.enc --target-db NAME` restores into an isolated database with all writers off, verifies schema (Alembic head) and reports decisions and application/profile counts, replays known removals, re-applies current source policies and runs retention/purge and replan before any read. Keep the original database until recovery is verified. Backups stay off until `ops/backup.sh approve`; `ops/backup.sh run` then takes one encrypted local dump plus manifest with a rotation window. |

RoleRadar depends on the Mac being awake, logged in, and connected. Closing the lid, sleep, logout, and reboot can interrupt it. [Apple sleep and wake settings](https://support.apple.com/en-ie/guide/mac-help/mchle41a6ccd/mac)

To return to local use, turn off the Serve mapping and verify the URL fails. Stop the private server and select `local` mode. Resume the normal loopback workflow on the same database. Remove only RoleRadar's policy grant if appropriate. Leave unrelated tailnet rules or services in place. Remove the iPhone icon if you no longer use it.
