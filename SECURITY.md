# Security policy

## Supported deployment

This project is in early development. Use a trusted Docker host and a reviewed image. No formal security audit or support commitment is currently provided.

## Reporting vulnerabilities

Please report potential vulnerabilities privately through GitHub's private vulnerability reporting feature, if enabled, or contact the maintainer privately. Do not post exploit details, live calendar data, account details, tokens or credentials in a public issue. Include the affected image tag or digest, a sanitized reproduction and the expected versus actual behaviour.

## Operational precautions

- Never publish the feed, Baïkal admin or DAV endpoint to the internet.
- Prefer file-based Apple credentials (`ICLOUD_*_FILE`) over environment variables. File mounts are read directly; environment passwords are materialised only on tmpfs, never under `/sync-state` or `/feeds`. Historical sync-state backups from an earlier candidate may still contain a leftover password file—treat them as secret and rotate if needed. Use an Apple app-specific password and preferably a separate account with view-only calendar shares. See [docs/runtime-hardening.md](docs/runtime-hardening.md).
- Keep `.env`, credential files, Docker volumes, backups and subscription URLs private. Docker administrators can inspect container environments when env-based secrets are used.
- Use trusted HTTPS or an encrypted tunnel for remote clients; disable or redact proxy logs containing feed URLs.
- If a token leaks, stop the feed service immediately. Rotate the stored token and recreate the feed service before restoring access. Revoking the Apple password alone does not invalidate cached ICS URLs. See [docs/runtime-hardening.md](docs/runtime-hardening.md).
- Withdrawn calendars are removed from published feeds after the next successful sync; obsolete feed URLs must 404. Stop the feed first when removing calendars for privacy reasons.
- Test against a disposable calendar before using important data. Do not bypass vdirsyncer's deletion safeguards.
- Review upstream dependencies, licences and container changes before distributing or deploying updates.

The bridge enforces read-only access in its CalDAV transport. iCloud requests can use only `GET`, `HEAD`, `OPTIONS`, `PROPFIND` and `REPORT`. A missing configured iCloud collection aborts without a creation prompt. The app-specific password itself may have broader permissions on Apple's servers.

The transport sends Apple credentials only over verified HTTPS on port 443 to `caldav.icloud.com` and numbered `pN-caldav.icloud.com` shards. DAV links may delegate from the bootstrap host to an approved shard. Redirects must stay on the same scheme, host and port. Baïkal credentials stay on the private Compose origin `http://baikal:80`. The CalDAV transport and ICS exporter ignore environment proxies, and the exporter rejects all redirects.
