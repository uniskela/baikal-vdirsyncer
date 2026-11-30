# Advanced manual setup

The automatic Compose deployment in the main README is recommended. This legacy guide uses a separate project directory and the original `compose.manual.yaml` file copied to `compose.yaml`. It requires manual credential files and calendar mappings. Do not mix its volumes with the automatic setup.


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

At https://account.apple.com/ generate an app-specific password under Sign-In and Security. Two-factor authentication is required. Do not use your normal Apple password. For stronger isolation, use a separate Apple Account with private view-only shares of the selected calendars, where supported. The bridge enforces read-only CalDAV requests. Apple app-specific passwords can have broader access and apply to the account.

```bash
./init-secrets.sh
nano config/vdirsyncer.ini
```

Enter the app-specific password and Baïkal phonebox user's password in the prompts. Enter your Apple Account email in the local config. Keep read_only = true, conflict_resolution = "a wins", partial_sync = "revert". The wrapper rejects unexpected settings. Secret files are excluded from Git and Docker build context, protected by local permissions but not encrypted at rest. The sync and feed services run as UID/GID `10001`. Host bind-mounted `secrets/*` are not rewritten by migration; make them readable by that user (`chown 10001:10001 secrets/*` and `chmod 640 secrets/*`). Never send or commit them. Back up your calendars independently.

Before the first start on volumes created by an older root-owned image, run the one-shot migrator (also a dependency of `sync` and `feed`):

```bash
docker compose run --rm migrate
```

Migration recursively repairs nested `sync_state` (including `mirror/*.items`) and `feeds` ownership for UID/GID `10001`, without following escaping symlinks and without modifying `./secrets`. It is idempotent. If migration did not succeed, sync refuses to start.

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

Discovery fails without a prompt if a mapped iCloud calendar is missing. Correct the mapping and rerun discovery. If sync reports an invalid discovery cache, rerun discovery to refresh the cache and keep the existing item synchronization state. Do not use force-delete, repair or metadata sync. Test creation, modification, deletion, recurring/all-day events, DST and a local-only edit that must not reach Apple. Only then connect important calendars.

The feed retains the last successful exports on failed sync or fetch. Each file is replaced with an atomic rename after full staging; ICS files are replaced before `index.json`, then obsolete feeds are withdrawn. This is generation-ordered, not a single multi-file filesystem transaction or a backup. See [runtime-hardening.md](runtime-hardening.md). Removed Apple events ordinarily disappear from the replica. Investigate suspicious mass-deletion errors; never override them blindly.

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

Rotate a leaked feed token (stop feed first so old URLs stop serving):

```bash
docker compose stop feed
umask 077
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > secrets/feed-token
chown 10001:10001 secrets/feed-token
chmod 640 secrets/feed-token
docker compose up -d --force-recreate feed
```

Revoke the Apple app-specific password if compromised, and stop the feed as cached data remains. Recreate services after changing secret files. Back up config, secrets, baikal_config, baikal_data and sync_state securely; stop Baïkal and sync for consistent SQLite backups. Never use docker compose down -v unless intentionally deleting all volumes.

Updates: docker compose pull then docker compose up -d --no-build. Prefer reviewed SHA tags or image digests and do not auto-update a service holding Apple credentials.

## Verification and limitations

Run `python3 -m unittest -v` and `sh test-source.sh IMAGE_TAG` against a locally built image. GitHub Actions validates Compose, builds the image, runs synthetic CalDAV tests for both sync modes, and checks Baïkal-to-ICS export. Live iCloud and PhoneBox interoperability still require verification. Python transitive dependencies are unlocked. Feed auth uses a shared bearer token, and all event details are replicated without redaction. Local DAV uses Basic auth on a private Docker network. vdirsyncer logs may contain calendar metadata. No mDNS advertisement or push updates.

References: [vdirsyncer iCloud](https://vdirsyncer.pimutils.org/en/stable/tutorials/icloud.html), [configuration](https://vdirsyncer.pimutils.org/en/stable/config.html), [Baïkal image](https://hub.docker.com/r/bfren/baikal), [ICS export](https://sabre.io/dav/ics-export-plugin/), [Apple app-specific passwords](https://support.apple.com/en-au/102654), [PhoneBox](https://ersinkoc.github.io/phonebox/settings/).
