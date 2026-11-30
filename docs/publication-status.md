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

`workflow_dispatch` remains available for **validation only**. It uses the same
read-only permissions and cannot publish.

## What this revision does not include

- No automatic GHCR publication on merge, PR, tag, or manual validation.
- No release / promotion workflow.
- No vulnerability waiver mechanism.
- No replacement release-authorisation mechanism.

A separate, explicitly authorised publication design may be introduced later.
Until then, no **current** CI path in this repository may publish an image.

## Residual historical risks

The freeze applies to the workflow definition on current `main`. It does **not**
rewrite history. Independent review identified residual paths that the freeze
alone does not erase:

1. **Historical workflow re-runs.** Older Actions runs used
   `Build and Publish Docker Image`, which granted `packages: write` and ran
   `docker login` / `docker push`. Re-running those jobs replays the workflow
   as recorded for that run, not the frozen definition on `main`.
2. **Tag pushes against pre-freeze commits.** Commits from before the freeze
   still contain the publish workflow and its `v*` tag trigger. Pushing a
   matching tag that resolves to such a commit can start that historical
   definition.
3. **`workflow_dispatch` on historical definitions.** Dispatching or
   re-dispatching an old publish workflow (including environment-probe era
   trees) is outside the freeze’s live control plane.

These paths are mitigated operationally by restricting GHCR Actions write
access at the package/registry ACL. That restriction is an external control:
do not treat the freeze workflow text as sufficient by itself against
re-runs, tag pushes to old SHAs, or historical dispatches. Do not re-run
historical publish workflows or restore registry tags without separate
authorisation.

## Historical full-image Actions artifacts

Before widening repository or Actions visibility, remove unexpired
`release-candidate-*` artifacts that contain full image archives (~79 MiB).
The inventory and deletion gate for the source-only v0.1.0 release are in
[source-release-v0.1.0.md](source-release-v0.1.0.md). **Do not delete them
without explicit approval.**

Current validation uploads `release-audit-*` report bundles only (not image
tarballs).

## Stage 1 / validation checks retained

The freeze only removes registry publication authority. Validation on `main`
must continue to:

- Validate `compose.yaml`, `compose.manual.yaml`, and
  `compose.manual.yaml` + `compose.build.yaml`
- Run `sh test-source.sh` against the built image
- Pin Compose services to the built image via an override file
- Upload audit reports and keep publication-freeze unit tests
