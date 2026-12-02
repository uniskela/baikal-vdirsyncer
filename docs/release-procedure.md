# Release procedure

**Status: gated.** Validation CI is always on. GHCR publication and automated
GitHub releases stay off until [`.github/publish-enabled`](../.github/publish-enabled)
is `true`.

## Source-only v0.1.0

The `v0.1.0` tag is **source-only** at
`7de1d823fa8fecf342e8871852726c0d7e20a11a`. Build `linux/amd64` locally from
that tag. It was published before the gated GHCR workflow existed.

## Dry-run (gate stays disabled)

```bash
gh workflow run "Release Image" --ref main
```

This runs the gate and read-only validation only. It must not push to GHCR or
create a release while `.github/publish-enabled` is `false`.

## Publishing a later version (after activation)

1. Land the change on `main` and wait for read-only validation to pass.
2. Confirm redistribution material in
   [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) still matches the image.
3. Confirm the `release` environment requires maintainer approval and allows
   only `v*.*.*` tags.
4. Ensure `.github/publish-enabled` is `true` on the commit you will tag.
5. Create an annotated semver tag on that **main** commit, for example:

   ```bash
   git tag -a v0.2.0 -m "baikal-vdirsyncer v0.2.0"
   git push origin v0.2.0
   ```

6. The release job refuses unresolved vulnerabilities, publishes compliance
   assets first (idempotent on retry), pushes `sha-…` via Docker CLI, verifies
   the remote config digest, then digest-preserves `v0.2.0` and `latest`.

Do not tag commits that are not on `main`. Do not re-run historical publish
workflow runs. Keep GHCR Actions write ACLs restricted. See
[publication-status.md](publication-status.md).

## Disposable-registry rehearsal

```bash
sh scripts/rehearse-publication.sh
# Or reuse a local image when disk is tight:
# REHEARSE_IMAGE=baikal-vdirsyncer:stage2b sh scripts/rehearse-publication.sh
```

Builds (or reuses) the AMD64 image, pushes to a local `registry:2` on loopback,
verifies config/manifest digests across tags, retries promotion, and assembles
the corresponding-source bundle. It never touches GHCR.

## Local / GHCR install

- GHCR: `docker pull ghcr.io/uniskela/baikal-vdirsyncer:vX.Y.Z` (after a
  published release).
- Local build: follow the README when no image has been published yet.
