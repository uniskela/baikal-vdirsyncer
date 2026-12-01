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
| Push of a `vMAJOR.MINOR.PATCH` tag (gate off) | `Release Image` → read-only validation | None |
| Push of a `vMAJOR.MINOR.PATCH` tag (gate on) | Same build job publishes compliance assets, then the tested image | GHCR tags + GitHub release |
| `workflow_dispatch` of `Release Image` | Gate + read-only validation dry-run | None |
| Manual `workflow_dispatch` of the build workflow | `Build, Test and Audit Image` | None |

Ordinary validation enters through `docker.yml`, which calls reusable
`ci-image.yml` (read-only). That path does not upload image archives (public
repos make Actions artifacts world-readable) and does not push to GHCR. It
uploads audit reports (findings, SBOM, licence summary, image id, base
digests) for review. Gated publication calls `ci-image-publish.yml` instead.

## Activation

1. Confirm [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) redistribution
   checklist remains accurate for the image about to ship.
2. Keep GHCR package write restricted so historical workflow re-runs cannot
   push (package/registry ACL). **Preserve this historical restriction.**
3. Change `.github/publish-enabled` from `false` to `true` in a reviewed
   commit on `main`.
4. Push a new annotated `vMAJOR.MINOR.PATCH` tag that points at that tip.

Until step 3, tag pushes and release dry-runs only build, test and audit.

## What publication does when enabled

- Reuses the same build, test and security scan steps via `workflow_call`.
- Fails closed on unresolved vulnerability findings.
- Publishes SBOM, licence summary, notices and corresponding source on the
  GitHub release **before** any registry write.
- Copies the **exact tested** local `linux/amd64` image with `skopeo` to
  `ghcr.io/uniskela/baikal-vdirsyncer` tags `$VERSION`, `latest` and
  `sha-$GIT_SHA`, verifying the registry digest against `skopeo inspect` on
  the local daemon image.
- Never uploads a full image archive as an Actions artifact.

## Preventing historical workflows from publishing

The freeze on `main` does not rewrite Actions history. Residual paths:

1. **Historical workflow re-runs.** Older runs that published containers still
   carry `packages: write` in their recorded YAML. Do not re-run them. Keep
   GHCR Actions write ACLs tight.
2. **Tag pushes against pre-gate commits.** The current gate refuses trees
   whose workflow `name:` is the historical publish title, and refuses
   `packages: write` on `docker.yml` as a static YAML key.
3. **`workflow_dispatch` on historical definitions.** Outside this control
   plane; rely on registry ACL and operator discipline.

Only the gated `Release Image` path on a publish-enabled tip is authorised
to push. Validation CI on ordinary commits never gains publication authority.

## Stage 1 / validation checks retained

Validation on `main` must continue to:

- Validate `compose.yaml`, `compose.manual.yaml`, and
  `compose.manual.yaml` + `compose.build.yaml`
- Run `sh test-source.sh` against the built image
- Pin Compose services to the built image via an override file
- Upload audit reports and keep publication-gate unit tests
