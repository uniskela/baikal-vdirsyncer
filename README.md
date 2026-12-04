# Baïkal + vdirsyncer

**Self-hosted iCloud Calendar to private iCal (ICS) feeds, deployed with Docker Compose.**

[![Docker build](https://github.com/uniskela/baikal-vdirsyncer/actions/workflows/docker.yml/badge.svg)](https://github.com/uniskela/baikal-vdirsyncer/actions/workflows/docker.yml)

Subscribe to your Apple calendars from applications that accept ICS URLs without enabling public iCloud calendar sharing. Designed for trusted home networks, self-hosted dashboards and applications such as [PhoneBox](https://github.com/ersinkoc/phonebox).

> **linux/amd64 only.** `v0.1.0` is source-only. Automated GHCR publication is prepared but **disabled** until the maintainer enables [`.github/publish-enabled`](.github/publish-enabled). Prefer a published GHCR tag when one exists; otherwise build locally. See [docs/publication-status.md](docs/publication-status.md).

## Features

- Automatic Baïkal and SQLite initialization on first launch.
- Calendar discovery by display name; no manual calendar IDs.
- Select individual iCloud calendars or mirror all accessible calendars.
- One-way replication via vdirsyncer, with read-only HTTP methods enforced for iCloud.
- Private, token-protected ICS feeds and a JSON calendar index.
- Persistent local storage and cached feeds retained when sync fails.
- No exposed Baïkal administration port, public iCloud sharing or external database.

## How it works

```mermaid
flowchart LR
    A[iCloud Calendar] -->|CalDAV over HTTPS| B[vdirsyncer]
    B -->|One-way sync| C[Baïkal / SQLite]
    C --> D[Private ICS feed server]
    D --> E[PhoneBox / ICS clients]
```

The Compose stack includes a one-time setup service and three long-running services: Baïkal, sync worker and feed server. All use the same Linux AMD64 container image.

## Quick start

Requirements: Docker Engine or Docker Desktop in Linux-container mode, Docker Compose v2, a trusted **AMD64** host, and outbound HTTPS to iCloud.

### 1. Create an Apple app-specific password

Sign in at [account.apple.com](https://account.apple.com/) and select **Sign-In and Security → App-Specific Passwords**. Create a password for this bridge. Two-factor authentication is required.

For stronger isolation, consider a separate Apple Account with view-only shares of only the calendars you want to replicate.

### 2. Get the image

**From GHCR** (when a published release exists):

```bash
docker pull ghcr.io/uniskela/baikal-vdirsyncer:v0.2.0   # or another released tag / :latest
```

Public pulls do not need `docker login`. Check [Releases](https://github.com/uniskela/baikal-vdirsyncer/releases) for digests and compliance assets (SBOM, notices, corresponding source).

**Local build** (required for `v0.1.0`, and whenever no GHCR image is published yet):

```bash
git clone https://github.com/uniskela/baikal-vdirsyncer.git
cd baikal-vdirsyncer
git checkout v0.1.0
docker build --platform linux/amd64 -t ghcr.io/uniskela/baikal-vdirsyncer:latest .
```

Compose references `ghcr.io/uniskela/baikal-vdirsyncer:latest`. Tag a pulled version as `:latest` or edit the Compose image reference to match the tag you installed.

### 3. Configure credentials and Compose

Work in a deployment directory (the clone itself is fine). Create `.env` beside `compose.yaml`.

**Recommended:** file-based Apple credentials created interactively (readable by UID `10001`). Avoid putting the password on the command line or in shell history:

```bash
mkdir -p secrets
umask 077
read -r -p "Apple Account email: " ICLOUD_USER
printf '%s' "$ICLOUD_USER" > secrets/icloud-username
read -r -s -p "App-specific password: " ICLOUD_PASS; echo
printf '%s' "$ICLOUD_PASS" > secrets/icloud-password
unset ICLOUD_USER ICLOUD_PASS
chmod 640 secrets/icloud-username secrets/icloud-password
# Sync/feed run as UID/GID 10001 and must read these host bind mounts.
# Use sudo when your login user cannot chown to 10001 (typical on Linux).
# Rootless Docker or Docker Desktop may map UIDs differently—ensure the
# container user can read the files.
sudo chown 10001:10001 secrets/icloud-username secrets/icloud-password
```

```dotenv
ICLOUD_USERNAME_FILE=/run/icloud-credentials/username
ICLOUD_APP_PASSWORD_FILE=/run/icloud-credentials/password
ICLOUD_CALENDARS='["Personal","Work"]'
FEED_BIND=127.0.0.1
```

Uncomment the credential volume mounts under the `sync` service in `compose.yaml` (they are documented there), or add:

```yaml
# under services.sync.volumes
- ./secrets/icloud-username:/run/icloud-credentials/username:ro
- ./secrets/icloud-password:/run/icloud-credentials/password:ro
```

Environment variables `ICLOUD_USERNAME` and `ICLOUD_APP_PASSWORD` remain supported for compatibility. Prefer files: they are read from the mount; env passwords are materialised only on tmpfs for each sync and wiped afterwards. See [docs/runtime-hardening.md](docs/runtime-hardening.md).

Use exact, unique calendar display names from iCloud. Start with a disposable test calendar. Never commit `.env` or `secrets/`.

### 4. Start the stack

```bash
docker compose up -d --pull never
```

`--pull never` keeps Compose on your local image. Portainer and similar managers can use the same Compose file after the image is built and tagged on that host.

Baïkal's database, local credentials and feed token are created automatically. Check initialization and synchronization:

```bash
docker compose logs --tail=50 setup sync
```

A successful sync reports `Sync succeeded: N calendar(s)`.

### 5. Get your ICS subscription URLs

Retrieve the generated token privately:

```bash
docker compose exec --user 10001 feed cat /feed-secrets/feed-token
```

Open this URL in your browser (replace the placeholder token):

```text
http://127.0.0.1:8090/ical/YOUR_TOKEN/index.json
```

The index is available after the first successful sync and contains entries like:

```json
[
  {
    "name": "Personal",
    "file": "calendar-0123456789abcdef01234567.ics"
  }
]
```

Append the returned filename to the same base URL:

```text
http://127.0.0.1:8090/ical/YOUR_TOKEN/calendar-0123456789abcdef01234567.ics
```

In PhoneBox, open **Settings → General → Calendars**, add the subscription URL and add an Agenda widget. Other ICS-compatible applications can use the same URL.

The default address is accessible only on the Docker host. For a remote host, use an SSH tunnel or configure trusted internal network access as described below.

## Configuration

| Variable | Required | Description |
| --- | --- | --- |
| `ICLOUD_USERNAME_FILE` | Recommended | Path to a file containing the Apple Account email. |
| `ICLOUD_APP_PASSWORD_FILE` | Recommended | Path to a file containing the app-specific password. |
| `ICLOUD_USERNAME` | Compatibility | Apple Account email when files are not used. |
| `ICLOUD_APP_PASSWORD` | Compatibility | App-specific password when files are not used. |
| `ICLOUD_CALENDARS` | Yes | JSON array of unique calendar names, or the literal `all`. |
| `FEED_BIND` | No | Host IP address to bind port 8090 to. Defaults to `127.0.0.1`. |

See [docs/runtime-hardening.md](docs/runtime-hardening.md) for non-root runtime behaviour, feed limits, withdrawal/token rotation and network isolation.

The worker waits 300 seconds after each completed sync. The feed server listens on port 8090; the calendar application's refresh interval is independent. The current Compose file sets the Baïkal timezone to Australia/Sydney and the sync interval to 300 seconds; change those service environment values if needed.

## Internal network access

Set `FEED_BIND` to your Docker host's reserved LAN IP only when remote clients need access. Recreate the feed service:

```bash
docker compose up -d --pull never --force-recreate feed
```

Use that host IP instead of localhost in your subscription URLs. Restrict access with Docker-aware firewall rules or network ACLs. Prefer internal HTTPS with a trusted certificate, or an encrypted tunnel such as Tailscale Serve restricted to authorized devices. Do not use router port forwarding, public tunnels or Tailscale Funnel. Plain HTTP exposes calendar data and the token to network observers.

## Security and privacy

- iCloud is the source of truth. The worker is configured with `read_only = true`, `conflict_resolution = "a wins"` and `partial_sync = "revert"`.
- This is a client-side write restriction, not an Apple-enforced permission boundary. An Apple app-specific password is not limited to an individual calendar.
- The Apple credential is supplied only to the sync service. Prefer file mounts so the password is not present in the process environment. Docker administrators can still inspect mounts and env. The database, calendar data and secrets are not encrypted at rest by this project.
- The feed token is shared across published calendars. Treat the full URL like a password; do not include it in public screenshots, issue reports or proxy access logs.
- Calendar descriptions, addresses, meeting links and other event details are replicated without redaction.
- Sync failures can leave last-known-good feeds available. This is a cache, not a backup or a guarantee of freshness.
- Stop the feed before removing a calendar for privacy reasons. Previously replicated data may remain in the local database and backups. Revoking an Apple password does not revoke cached feeds.

See [SECURITY.md](SECURITY.md) for vulnerability reporting and further precautions.

## Maintenance, updates and troubleshooting

| Problem | Action |
| --- | --- |
| No feeds yet | Check `docker compose logs --tail=100 setup sync`; verify credentials, exact calendar names and that the first sync succeeded. |
| Index works on host but not another device | Check `FEED_BIND`, firewall rules and routing. Do not expose the service publicly. |
| Calendar name missing or ambiguous | Use unique exact display names; avoid duplicate names. |
| Events appear stale | Check the last successful sync message and the client's refresh interval. |
| Apple account changed | Create a fresh deployment with separate volumes; account changes are intentionally refused on an existing replica. |

### Updates

When using GHCR:

```bash
docker pull ghcr.io/uniskela/baikal-vdirsyncer:latest   # or a pinned vX.Y.Z
docker compose up -d --force-recreate
```

When building from source:

```bash
git fetch origin
git checkout v0.1.0   # or a newer reviewed tag
docker build --platform linux/amd64 -t ghcr.io/uniskela/baikal-vdirsyncer:latest .
docker compose up -d --pull never --force-recreate
```

Back up your local configuration and volumes securely. Stop Baïkal and the sync worker for consistent SQLite backups. Never use `docker compose down -v` unless intentionally deleting the replica and credentials.

## Development and contributing

Bug reports, documentation improvements and pull requests are welcome. Please use sanitized test data and never include actual calendar URLs, tokens, credentials or event payloads. Run:

```bash
python -m unittest -v
docker compose config --quiet
```

The validation workflow runs unit tests, validates Compose, builds the container, and smoke-tests automatic provisioning without pushing images. Semantic-version tags run the same checks through the gated release workflow; GHCR push stays off until `.github/publish-enabled` is `true`. Synthetic CalDAV tests exercise automatic and manual replication (`sh test-source.sh IMAGE_TAG`). Live iCloud interoperability of the hardened runtime remains pending.

### Tagging a release

With publication enabled and `main` clean and synced to `origin/main`, create the next annotated semver tag (this triggers `Release Image` and the existing `release` environment approval):

```bash
sh scripts/release.sh --dry-run patch    # preview next patch
sh scripts/release.sh patch              # vX.Y.Z+1
sh scripts/release.sh minor              # vX.Y+1.0
sh scripts/release.sh major              # vX+1.0.0
sh scripts/release.sh 0.2.0              # explicit version
```

The helper fetches remote tags, refuses existing tags and downgrades, checks `.github/publish-enabled`, asks for confirmation, pushes the tag, and prints the Actions URL for deployment approval. It does not change workflows or security gates. See [docs/release-procedure.md](docs/release-procedure.md).

The original manual setup is available in [docs/manual-setup.md](docs/manual-setup.md) for advanced users. It is separate from the automatic deployment and is not required for normal use.

## Credits and licensing

This project integrates independently maintained software:

- [Baïkal](https://github.com/sabre-io/Baikal) 0.13.0 — CalDAV server (GPL-3.0-only).
- [bfren/docker-baikal](https://github.com/bfren/docker-baikal) — upstream container base.
- [vdirsyncer](https://github.com/pimutils/vdirsyncer) 0.21.0 — CalDAV synchronization (BSD-3-Clause).
- [sabre/dav](https://github.com/sabre-io/dav) — DAV server and ICS export support.

The original bridge code and documentation are licensed under [MIT](LICENSE). Upstream software remains subject to its respective licence terms. See [third-party notices and distribution requirements](THIRD_PARTY_NOTICES.md). `v0.1.0` has no prebuilt image; later tags may publish to GHCR only after the publication gate is enabled. This is an independent project, not affiliated with Apple, Baïkal, vdirsyncer or PhoneBox.
