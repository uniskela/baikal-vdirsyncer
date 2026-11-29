# Publication status

GHCR publication is **deliberately disabled** pending separate authorisation.

## Current behaviour

| Event | Workflow | Registry effect |
| --- | --- | --- |
| Pull request to `main` | `Build, Test and Audit Image` | None |
| Push to `main` | `Build, Test and Audit Image` | None |
| Push of a `v*` tag | — | None (no workflow triggers on tags) |
| Manual `workflow_dispatch` of the build workflow | `Build, Test and Audit Image` | None |

The validation workflow holds `contents: read` only. It does not grant
`packages: write`, does not log in to GHCR, and does not run `docker push`.
It uploads audit reports (findings, SBOM, licence summary, image id, base
digests) for manual review. It does not upload a container archive.

## What this revision does not include

- No automatic GHCR publication on merge, PR, tag, or manual validation.
- No release / promotion workflow.
- No vulnerability waiver mechanism.
- No replacement release-authorisation mechanism.

A separate, explicitly authorised publication design may be introduced later.
Until then, no CI path in this repository may publish an image.

## Stage 1 reconciliation

PR #1 (`security/source-transport-hardening`) also edits
`.github/workflows/docker.yml`. Its validation additions must be kept when
the branches are reconciled:

- Validate `compose.manual.yaml` and `compose.manual.yaml` + `compose.build.yaml`
- Run `sh test-source.sh` against the built image
- Pin Compose services to the built image via an override file instead of
  retagging `latest` for the local DAV/ICS job

This freeze only removes registry publication authority. It must not drop
those Stage 1 checks during merge or rebase.
