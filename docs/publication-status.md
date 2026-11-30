# Publication status

GHCR publication is **implemented but disabled**. Ordinary commits and pull
requests stay on the read-only validation workflow. Tag releases only publish
when [`.github/publish-enabled`](../.github/publish-enabled) contains exactly
`true` after redistribution requirements are satisfied and the maintainer
approves activation.

## Current behaviour

| Event | Workflow | Registry effect |
| --- | --- | --- |
| Pull request to `main` | `Build, Test and Audit Image` | None |
| Push to `main` | `Build, Test and Audit Image` | None |
| Push of a `vMAJOR.MINOR.PATCH` tag | `Release Image` → reusable validation | None while `.github/publish-enabled` is `false` |
| Push of a `vMAJOR.MINOR.PATCH` tag with publish enabled | Validation, then GHCR push + GitHub release | Publishes the tested AMD64 archive |
| Manual `workflow_dispatch` of the build workflow | `Build, Test and Audit Image` | None |

The validation workflow holds `contents: read` only. It does not grant
`packages: write`, does not log in to GHCR, and does not run `docker push`.
It uploads audit reports (findings, SBOM, licence summary, image id, base
digests) for manual review. On the gated release path it may also retain the
tested image archive as a short-lived Actions artifact for the publish job.

`workflow_dispatch` remains available for **validation only**.

## Activation

1. Confirm [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) redistribution
   checklist remains accurate for the image about to ship.
2. Keep GHCR package write restricted so historical workflow re-runs cannot
   push (package/registry ACL).
3. Change `.github/publish-enabled` from `false` to `true` in a reviewed
   commit on `main`.
4. Push a new annotated `vMAJOR.MINOR.PATCH` tag that points at that tip (or a
   later commit that still contains the gated release workflow).

Until step 3, tag pushes only build, test and audit.

## What publication does when enabled

- Reuses the same build, test and security scan steps via `workflow_call`.
- Publishes the **exact tested** `linux/amd64` archive (no rebuild) to
  `ghcr.io/uniskela/baikal-vdirsyncer` with tags `$VERSION`, `latest` and
  `sha-$GIT_SHA`.
- Creates a GitHub release with generated notes plus SBOM, licence summary,
  `LICENSE`, `THIRD_PARTY_NOTICES.md` and the corresponding-source tarball.

## Preventing historical workflows from publishing

The freeze on `main` does not rewrite Actions history. Residual paths:

1. **Historical workflow re-runs.** Older runs of
   `Build and Publish Docker Image` still carry `packages: write` in their
   recorded YAML. Do not re-run them. Keep GHCR Actions write ACLs tight.
2. **Tag pushes against pre-gate commits.** Commits from before the gated
   release workflow (or that still contain the historical publish title) must
   not be tagged. The current `Release Image` gate refuses trees that still
   contain `Build and Publish Docker Image` and refuses
   `packages: write` on `docker.yml`.
3. **`workflow_dispatch` on historical definitions.** Outside this control
   plane; rely on registry ACL and operator discipline.

Only the gated `Release Image` workflow on a publish-enabled tip is authorised
to push. Validation CI on ordinary commits never gains publication authority.

## Stage 1 / validation checks retained

Validation on `main` must continue to:

- Validate `compose.yaml`, `compose.manual.yaml`, and
  `compose.manual.yaml` + `compose.build.yaml`
- Run `sh test-source.sh` against the built image
- Pin Compose services to the built image via an override file
- Upload audit reports and keep publication-gate unit tests
