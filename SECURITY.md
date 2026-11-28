# Security policy

## Supported deployment

This project is in early development. Use a trusted Docker host and a reviewed image. No formal security audit or support commitment is currently provided.

## Reporting vulnerabilities

Please report potential vulnerabilities privately through GitHub's private vulnerability reporting feature, if enabled, or contact the maintainer privately. Do not post exploit details, live calendar data, account details, tokens or credentials in a public issue. Include the affected image tag or digest, a sanitized reproduction and the expected versus actual behaviour.

## Operational precautions

- Never publish the feed, Baïkal admin or DAV endpoint to the internet.
- Use an Apple app-specific password and preferably a separate account with view-only calendar shares.
- Keep `.env`, Docker volumes, backups and subscription URLs private. Docker administrators can inspect container environments.
- Use trusted HTTPS or an encrypted tunnel for remote clients; disable or redact proxy logs containing feed URLs.
- If a token leaks, stop the feed service immediately. Rotate the stored token and recreate the feed service before restoring access. Revoking the Apple password alone does not invalidate cached ICS URLs.
- Test against a disposable calendar before using important data. Do not bypass vdirsyncer's deletion safeguards.
- Review upstream dependencies, licences and container changes before distributing or deploying updates.

The Apple-side credential is not scoped to read-only access by this bridge. The project relies on vdirsyncer's read-only source configuration; independent security review is still outstanding.
