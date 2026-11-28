# Baïkal + vdirsyncer — private iCloud calendar bridge

## Quick start (experimental)

No manual Baïkal wizard, local account, configuration files or calendar IDs are required. The default [compose.yaml](compose.yaml) uses the private GHCR image and automatically provisions a new dedicated Baïkal database and random local credentials. It has no published admin/DAV port.

1. Generate an Apple app-specific password at https://account.apple.com/ (two-factor authentication required). Prefer a separate Apple account with view-only calendar shares.
2. Authenticate your Docker host to GHCR (a classic PAT with read:packages and package access).
3. Save compose.yaml and create a local .env (never commit it):

```env
ICLOUD_USERNAME=your-apple-email@example.com
ICLOUD_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
ICLOUD_CALENDARS='["Personal"]'
FEED_BIND=127.0.0.1
```

Use exact calendar display names, or deliberately set ICLOUD_CALENDARS=all to mirror all calendars accessible to this account. Start with a disposable calendar. Names must be unique. Docker administrators can inspect the sync container's environment, so keep this host trusted. Use the Docker host's reserved LAN IP for FEED_BIND only if needed and restrict network access; use internal HTTPS or an encrypted tunnel. Never expose publicly.

```bash
docker compose up -d
docker compose logs --tail=50 setup sync
docker compose exec feed cat /feed-secrets/feed-token
```

Open http://DOCKER_HOST:8090/ical/YOUR_TOKEN/index.json (use localhost for the default bind). It lists calendar names and filenames after the first successful sync. Add http://DOCKER_HOST:8090/ical/YOUR_TOKEN/FILENAME to PhoneBox. Treat the whole URL as a password.

The sync worker discovers calendars, creates missing **local** collections, syncs one-way with read_only=true on Apple, and publishes read-only cached feeds every five minutes after each completed run. App-specific credentials are not Apple-side read-only; use a view-only shared account for stronger protection. On errors last good feeds can remain visible. Stop feed access before changing privacy selections; stale local Baïkal data/backups need separate removal. The automatic deployment uses separate volumes from the old manual deployment and does not migrate existing installations. This is new, experimental provisioning; live iCloud and PhoneBox integration still needs verification. Do not override deletion safeguards or use down -v unless deliberately deleting the entire local replica.

## Advanced/manual installation

The original manual deployment is retained as compose.manual.yaml. All commands in the manual instructions below assume you copy it to compose.yaml in a **separate** project directory. Do not mix the automatic and manual installations.


**Experimental, not yet validated with live iCloud.** One Linux AMD64 image used in three Compose services: Baïkal, one-way vdirsyncer worker and a cached read-only ICS server. No public iCloud sharing is required. PhoneBox and other ICS consumers only receive the feed URL, not Apple credentials.

## 1. Deploy

Run on a trusted Linux Docker host (Docker Compose v2, Bash, Python 3). Windows users can manage it using PowerShell SSH; Docker Desktop users can use WSL2 with Linux containers. Keep runtime credentials on the host only.

Clone this private repository using authenticated Git or SSH. Authenticate to GHCR with a classic GitHub PAT with read:packages and access to the package:

```bash
git clone git@github.com:uniskela/baikal-vdirsyncer.git
cd baikal-vdirsyncer
read -rsp "GHCR token: " CR_PAT; echo
printf '%s' "$CR_PAT" | docker login ghcr.io -u uniskela --password-stdin
unset CR_PAT
cp -n .env.example .env
cp -n config/vdirsyncer.example.ini config/vdirsyncer.ini
docker compose pull
docker compose up -d baikal
```

Alternatively build locally (set BRIDGE_IMAGE=local/baikal-vdirsyncer:dev in .env):

```bash
docker compose -f compose.yaml -f compose.build.yaml build baikal
docker compose -f compose.yaml -f compose.build.yaml up -d baikal
```

For local builds use both Compose files for subsequent commands too.

Baïkal's admin port and the feed port initially bind to localhost. From Windows PowerShell, tunnel to the Linux Docker host:

```powershell
ssh -N -L 8088:127.0.0.1:8088 -L 8090:127.0.0.1:8090 YOUR_USER@DOCKER_HOST_IP
```

Open http://127.0.0.1:8088/admin/ and keep the tunnel running.

## 2. Set up Baïkal

Use SQLite, your timezone, a strong unique admin password, CalDAV enabled and Basic DAV authentication. Disable CardDAV if available. Create a dedicated user named phonebox with a different password. Create an empty calendar with URI personal (not just its display name); create additional empty calendars for each approved mapping. Never expose the admin/DAV port to the LAN or internet. Do not attach editing clients or configure SMTP.

## 3. Authorize iCloud safely

At https://account.apple.com/ generate an app-specific password under Sign-In and Security. Two-factor authentication is required. Do not use your normal Apple password. For stronger isolation, use a separate Apple Account with private view-only shares of the selected calendars, where supported. The vdirsyncer read_only flag is a client-side restriction, not an Apple-side credential permission. An app-specific password is not calendar-scoped.

```bash
./init-secrets.sh
nano config/vdirsyncer.ini
```

Enter the app-specific password and Baïkal phonebox user's password in the prompts. Enter your Apple Account email in the local config. Keep read_only = true, conflict_resolution = "a wins", partial_sync = "revert". The wrapper rejects unexpected settings. Secret files are excluded from Git and Docker build context, protected by local permissions but not encrypted at rest. Never send or commit them. Back up your calendars independently.

## 4. Select calendars and test

```bash
docker compose run --rm sync list
```

This uses an ephemeral filesystem target to discover IDs, without synchronizing events into Baïkal. Accept temporary directory creation if necessary. Edit the collections line of the local config with the actual IDs and Baïkal URIs:

```ini
collections = [["personal", "ACTUAL_ICLOUD_ID", "personal"], ["work", "OTHER_ICLOUD_ID", "work"]]
```

Create each corresponding empty Baïkal calendar first. Start with a disposable iCloud calendar. Keep the scheduled sync stopped during manual discovery or sync.

```bash
docker compose run --rm sync discover
docker compose run --rm sync once
docker compose up -d feed
```

If discovery asks to create anything on Apple, decline and correct the mapping. Do not use force-delete, repair or metadata sync. Test creation, modification, deletion, recurring/all-day events, DST and a local-only edit that must not reach Apple. Only then connect important calendars.

The feed retains the last successful exports on failed sync or fetch. Files are individually atomically replaced; this is not a transactional snapshot or a backup. Removed Apple events ordinarily disappear from the replica. Investigate suspicious mass-deletion errors; never override them blindly.

```bash
docker compose up -d sync
docker compose logs --tail=50 sync
```

The worker syncs immediately, then waits 300 seconds after each run. Monitor success timestamps; feeds can become stale.

## 5. PhoneBox

Retrieve the token privately using cat secrets/feed-token. With the SSH tunnel connected, add this URL under PhoneBox desktop settings (http://127.0.0.1:8765), General > Calendars, then add an Agenda widget:

```text
http://127.0.0.1:8090/ical/YOUR_TOKEN/personal.ics
```

The token grants access to every published calendar with a known alias. Treat the entire URL as a password. Do not publish it or include it in proxy access logs or screenshots. PhoneBox may refresh on its own schedule.

For permanent LAN access, set FEED_BIND in .env to the Docker host's reserved LAN IPv4 (not 0.0.0.0), then run docker compose up -d --force-recreate feed. Restrict TCP 8090 to the trusted client or proxy via Docker-aware firewall/VLAN ACLs; Docker port mappings may bypass normal UFW rules. Prefer HTTPS via an internal reverse proxy with a trusted certificate, or Tailscale Serve with appropriate tailnet restrictions (not Funnel). If the proxy is in Docker on the same host, share a dedicated network with the feed only. Disable or redact proxy logs containing URLs. Do not set up router port forwards, public Cloudflare Tunnels, or public proxy routes. Plain HTTP exposes both events and token to network observers.

## 6. Maintenance

```bash
docker compose ps
docker compose logs --tail=100 sync
docker compose stop sync
docker compose run --rm sync once
docker compose up -d sync
```

Stop the worker before changing mappings and rerun discovery. Do not reuse aliases for different calendars without a clean migration. When removing a calendar for privacy, stop the feed first: replicas and stale caches remain until removed. After removal from mappings, successful publication removes old feed files, but Baïkal data and backups still need separate cleanup.

Rotate a leaked feed token:

```bash
umask 077
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > secrets/feed-token
docker compose up -d --force-recreate feed
```

Revoke the Apple app-specific password if compromised, and stop the feed as cached data remains. Recreate services after changing secret files. Back up config, secrets, baikal_config, baikal_data and sync_state securely; stop Baïkal and sync for consistent SQLite backups. Never use docker compose down -v unless intentionally deleting all volumes.

Updates: docker compose pull then docker compose up -d --no-build. Prefer reviewed SHA tags or image digests and do not auto-update a service holding Apple credentials.

## Verification and limitations

Run python3 -m unittest -v. Mocked tests verify the config guard, authenticated ICS export and last-good feed preservation. GitHub Actions validates Compose syntax, builds the image and checks vdirsyncer before publishing. Actual iCloud, Baïkal export, PhoneBox integration and upstream write prevention must still be verified. Base image and Python dependency tags are not fully digest/lock pinned; review before public release. Feed auth is a shared bearer token, not per-user authorization. All event details are replicated without redaction. Local DAV uses Basic auth on a private Docker network. vdirsyncer logs may contain calendar metadata. No mDNS advertisement or push updates.

References: [vdirsyncer iCloud](https://vdirsyncer.pimutils.org/en/stable/tutorials/icloud.html), [configuration](https://vdirsyncer.pimutils.org/en/stable/config.html), [Baïkal image](https://hub.docker.com/r/bfren/baikal), [ICS export](https://sabre.io/dav/ics-export-plugin/), [Apple app-specific passwords](https://support.apple.com/en-au/102654), [PhoneBox](https://ersinkoc.github.io/phonebox/settings/).
