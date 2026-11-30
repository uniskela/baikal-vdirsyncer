# Stage 2A runtime hardening

Runtime security controls after the Stage 1 transport freeze and the
publication freeze. Dependency and build integrity are covered by Stage 2B
(`docs/dependency-hardening.md`).

Approved post-Stage-2B main baseline for this remediation:
`a5e1da190a3fd1fff75e20f2cde2d62c8d31bfc1`.

## Least privilege

- The image defines a dedicated `bridge` user and group (UID/GID `10001`).
- Compose starts `sync` and `feed` as `user: "10001:10001"`. With
  `cap_drop: [ALL]` and `no-new-privileges:true`, in-process `setuid` cannot
  work, so the runtime user is set by Compose rather than by dropping root
  after start.
- Automatic mode: the one-shot `setup` service runs as root, provisions Baïkal,
  assigns ownership of Compose-managed secret volumes
  (`/local-secrets`, `/feed-secrets`) to `10001:10001` mode `0640`, and
  recursively migrates nested `/sync-state` and `/feeds` trees (including
  `mirror/*.items`) without following escaping symlinks.
- Manual mode: the one-shot `migrate` service (or
  `docker compose run --rm migrate`) performs the same writable-volume repair.
  Host bind-mounted files under `./secrets/` are **not** modified; make them
  readable by UID `10001` yourself (for example `chmod 640 secrets/*` and
  `sudo chown 10001:10001 secrets/*` when your login user cannot chown to
  that UID). Rootless Docker or Docker Desktop may map UIDs differently—
  ensure the container user can read the mounts.
- If migration did not succeed, sync refuses to start (fail closed) rather than
  silently serving only stale feeds forever.
- `read_only: true`, `cap_drop: [ALL]` and `no-new-privileges:true` remain in
  effect for sync and feed. `/tmp` is tmpfs.

## Credentials

Preferred configuration uses file-based Apple credentials on read-only mounts:

```dotenv
ICLOUD_USERNAME_FILE=/run/icloud-credentials/username
ICLOUD_APP_PASSWORD_FILE=/run/icloud-credentials/password
ICLOUD_CALENDARS='["Personal"]'
FEED_BIND=127.0.0.1
```

```yaml
volumes:
  - ./secrets/icloud-username:/run/icloud-credentials/username:ro
  - ./secrets/icloud-password:/run/icloud-credentials/password:ro
```

File-based passwords are passed to vdirsyncer as `password.fetch = ["command",
"cat", "<mount path>"]` and are never copied into `/sync-state` or `/feeds`.

Environment variables `ICLOUD_USERNAME` and `ICLOUD_APP_PASSWORD` remain
supported for compatibility. When the password comes from the environment it is
materialised only on tmpfs under `/tmp` (reused per-process path, mode `0600`)
for the duration of each sync and wiped afterwards. Container recreation also
clears tmpfs. Volume backups of `/sync-state` and `/feeds` do not contain newly
materialised Apple passwords.

An obsolete password file at `/sync-state/.icloud-app-password` from an earlier
candidate build is wiped and removed during migration. **Historical backups of
sync-state may still contain prior copies**; treat those backups as secret
material and rotate the Apple app-specific password if such a backup may have
leaked.

Failure logs emit only exception type names. Feed request logs are disabled
because the URL carries the bearer token.

## Feed resource limits

- At most eight concurrent HTTP handlers; excess connections are closed
  immediately.
- Each accepted connection has an inactivity timeout and an absolute deadline
  from accept (`FEED_ABSOLUTE_TIMEOUT`). Clients that periodically send bytes
  cannot evade the absolute deadline; the socket is closed when it expires and
  the connection slot is released.
- GET responses stream from disk in bounded chunks; HEAD returns metadata
  without reading the body.
- Paths are restricted to safe basenames under `/feeds`. Symlinks, directories
  and files larger than 32 MiB are rejected.

## Publication consistency

Publication is **generation-ordered**, not a single multi-file filesystem
transaction:

1. Every ICS payload and the optional index are fully staged and fsynced under
   `/feeds` before any visible replace.
2. Each visible replace uses an atomic rename (no truncated public files).
3. ICS files are replaced before `index.json`, so a new index never points at a
   missing newly published file.
4. Obsolete `.ics` files are withdrawn only after the index update.

A crash mid-replace can leave a mixed generation of complete old and new files;
last-good content remains for files not yet replaced. A failed export before
any replace begins leaves the previous feeds and index intact.

### Token rotation

1. Stop the feed service: `docker compose stop feed`.
2. Replace the token file with a new `token_urlsafe(32)` value.
   - Automatic: rewrite `/feed-secrets/feed-token` (Compose volume; owned by
     `10001:10001` mode `0640` after setup) or remove it and re-run `setup` only
     on a disposable install.
   - Manual: rewrite `secrets/feed-token` on the host (`chmod 640`, readable by
     UID `10001`), then recreate feed.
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
  `dav` network. Docker `internal: true` is intentionally not used: it blocks
  host-published ports on common engines. Instead `feed_net` disables IP
  masquerade (`enable_ip_masquerade: false`) so the feed has no NAT path to the
  internet while `FEED_BIND` port publish still works.
- Publish the feed only on a private address (`FEED_BIND=127.0.0.1` by
  default). For remote access use an SSH tunnel or a trusted reverse proxy
  with HTTPS. Redact or disable proxy access logs that would record the token
  path segment.

## Upgrade / migration

From baseline deployments that wrote root-owned volumes:

1. Automatic: `docker compose up` runs `setup`, which migrates nested
   `sync-state` and `feeds` (including item databases) to UID/GID `10001`.
2. Manual: `docker compose run --rm migrate` (also a `depends_on` of sync/feed)
   performs the same repair. Then start services as usual.
3. Calendar aliases, feed tokens and subscription URLs remain valid unless you
   deliberately rotate the token.
4. Migration is idempotent. Failed migration prevents sync startup.

## Limitations

- Baïkal still runs as provided by the upstream image.
- Disabling IP masquerade blocks Docker NAT egress from `feed`; a compromised
  process could still attempt host-bridge L2/L3 paths. Prefer host firewall
  rules for stronger containment.
- Publication ordering is best-effort across multiple files, not one atomic
  directory swap (the feeds path is a volume mount point).
- Feed connection slots are capped at eight. Excess connects are closed
  immediately, but a burst of clients that each hold a slot until the absolute
  deadline can still exhaust the pool for up to `FEED_ABSOLUTE_TIMEOUT` and
  delay legitimate requests until a slot frees. Prefer keeping the feed on a
  private `FEED_BIND` and reverse-proxy rate limits if abuse is a concern.
- Historical Actions runs that published images remain a residual registry
  risk controlled by GHCR write ACLs (see `docs/publication-status.md`).
