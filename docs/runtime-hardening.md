# Stage 2A runtime hardening

This document describes the runtime security controls introduced after the
Stage 1 transport freeze and the publication freeze. Dependency and build
integrity remain Stage 2B.

## Least privilege

- The image defines a dedicated `bridge` user and group (UID/GID `10001`).
- `sync` and `feed` run as `10001:10001` from process start. With
  `cap_drop: [ALL]` and `no-new-privileges:true`, in-process `setuid` is not
  available, so Compose sets the user directly.
- The one-shot `setup` service stays root so it can provision Baïkal and repair
  ownership of `/local-secrets`, `/feed-secrets`, `/sync-state` and `/feeds`
  on upgrades from earlier root-owned deployments.
- `read_only: true`, `cap_drop: [ALL]` and `no-new-privileges:true` remain in
  effect for sync and feed.

## Credentials

Preferred configuration uses file-based Apple credentials:

```dotenv
ICLOUD_USERNAME_FILE=/run/icloud-credentials/username
ICLOUD_APP_PASSWORD_FILE=/run/icloud-credentials/password
ICLOUD_CALENDARS='["Personal"]'
FEED_BIND=127.0.0.1
```

Mount the files read-only, for example:

```yaml
volumes:
  - ./secrets/icloud-username:/run/icloud-credentials/username:ro
  - ./secrets/icloud-password:/run/icloud-credentials/password:ro
```

Environment variables `ICLOUD_USERNAME` and `ICLOUD_APP_PASSWORD` remain
supported for compatibility. When they are used, the sync role materializes
the password under `/sync-state/.icloud-app-password` mode `0600` and points
vdirsyncer at that file. The password is never passed through `printenv`.

Failure logs emit only exception type names. Feed request logs are disabled
because the URL carries the bearer token.

## Feed resource limits

- At most eight concurrent HTTP handlers.
- Socket/request timeouts apply to accepted connections.
- GET responses stream from disk; HEAD returns metadata without reading the body.
- Paths are restricted to safe basenames under `/feeds`. Symlinks, directories
  and files larger than 32 MiB are rejected.

## Publication consistency

- ICS exports are staged and renamed into place. A failed export leaves the
  previous feeds intact.
- When an index is published, `index.json` is replaced in the same successful
  batch as the ICS files.
- Calendars removed from the configured selection are withdrawn: their `.ics`
  files are deleted after a successful publish and disappear from the index.
  Obsolete feed URLs then return 404.

### Token rotation

1. Stop the feed service: `docker compose stop feed`.
2. Replace `/feed-secrets/feed-token` with a new `token_urlsafe(32)` value
   (or remove it and re-run `setup` only when using a disposable install).
3. Start feed again: `docker compose up -d feed`.
4. Update every client subscription URL. Old token URLs must 404.

Revoking the Apple app-specific password does **not** invalidate cached ICS
URLs; rotate the feed token separately.

### Freshness and cache behaviour

Feed responses send `Cache-Control: private, no-store`. Clients and reverse
proxies must not treat feeds as publicly cacheable. Sync interval defaults to
300 seconds; feeds reflect the last successful export only.

## Network isolation

- `baikal` and `sync` share the `dav` network. Sync retains egress so it can
  reach iCloud over HTTPS.
- `feed` is attached only to `feed_net`, so it cannot reach Baïkal or the
  `dav` network. Docker `internal: true` is intentionally not used: it
  blocks host-published ports on common engines. Instead `feed_net` disables
  IP masquerade (`enable_ip_masquerade: false`) so the feed has no NAT path
  to the internet while `FEED_BIND` port publish still works.
- Publish the feed only on a private address (`FEED_BIND=127.0.0.1` by
  default). For remote access use an SSH tunnel or a trusted reverse proxy
  with HTTPS. Redact or disable proxy access logs that would record the token
  path segment.

## Upgrade compatibility

Upgrading from the baseline image that wrote root-owned volumes:

- Calendar aliases derived from collection IDs are unchanged.
- Existing feed tokens remain valid unless deliberately rotated.
- Item synchronization state under `/sync-state` is not deleted on a failed
  sync or a failed Apple-account check.
- Automatic and manual Compose modes both drop to the bridge user after
  startup repair.

## Limitations

- Baïkal itself still runs as provided by the upstream image.
- Disabling IP masquerade blocks Docker NAT egress from `feed`; a compromised
  feed process could still attempt direct L2/L3 paths on the host bridge.
  Prefer host firewall rules if you need stronger containment.
- Historical Actions runs that published images remain a residual registry
  risk controlled by GHCR write ACLs (see `docs/publication-status.md`).
- Stage 2B will address dependency and build integrity separately.
