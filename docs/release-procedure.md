# Release procedure

**Status: gated.** Validation CI is always on. GHCR publication and automated
GitHub releases stay off until [`.github/publish-enabled`](../.github/publish-enabled)
is `true`.

## Source-only v0.1.0

The `v0.1.0` tag is **source-only** at
`7de1d823fa8fecf342e8871852726c0d7e20a11a`. Build `linux/amd64` locally from
that tag. It was published before the gated GHCR workflow existed.

## Publishing a later version (after activation)

1. Land the change on `main` and wait for read-only validation to pass.
2. Confirm redistribution material in
   [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) still matches the image.
3. Ensure `.github/publish-enabled` is `true` on the commit you will tag.
4. Create an annotated semver tag on that commit, for example:

   ```bash
   git tag -a v0.2.0 -m "baikal-vdirsyncer v0.2.0"
   git push origin v0.2.0
   ```

5. The `Release Image` workflow builds, tests and audits the tag, pushes the
   tested AMD64 image to GHCR (`v0.2.0`, `latest`, `sha-…`), and creates the
   GitHub release with SBOM, notices and corresponding source.

Do not tag historical pre-freeze commits. Do not re-run historical
`Build and Publish Docker Image` jobs. See
[publication-status.md](publication-status.md).

## Local / GHCR install

- GHCR: `docker pull ghcr.io/uniskela/baikal-vdirsyncer:vX.Y.Z` (after a
  published release).
- Local build: follow the README when no image has been published yet.
