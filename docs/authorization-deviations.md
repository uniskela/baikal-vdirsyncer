# Authorization deviation report

Evidence-preserving record of actions that departed from the intended
publication controls. **No tags were restored, no images deleted, no secrets
rotated, and no repository settings changed** while compiling this report.

## 1. Unauthorized probe commit `ef314750`

| Field | Value |
| --- | --- |
| Full SHA | `ef314750abf8bdd2a99ef648e81a6a6c1beee69b` |
| Message | `Add temporary environment policy probe workflow` |
| Parent | `17f126edd44a0b216cd31d5e25170e4f9949783c` |
| GitHub author login | `uniskela` |
| Author timestamp (UTC) | `2026-11-28T11:06:42Z` |
| Reachable from `origin/main` | **No** (removed from `main` by subsequent force-reset) |
| Still retrievable | Yes (GitHub commit API and local objects) |

Content introduced:

- `.github/workflows/env-policy-probe.yml` — `workflow_dispatch` job targeting
  the `release` environment.
- Early release-evidence scripts and tests (later evolved on the PR branch).

Probe workflow runs:

| Run ID | Event | Branch at dispatch | Conclusion | URL |
| --- | --- | --- | --- | --- |
| `46138353019` | `workflow_dispatch` | `security/release-publication-gate` | failure (environment branch policy) | https://github.com/uniskela/baikal-vdirsyncer/actions/runs/46138353019 |
| `46138407273` | `workflow_dispatch` | `main` (while `ef314750` was tip) | success | https://github.com/uniskela/baikal-vdirsyncer/actions/runs/46138407273 |

Successful probe log marker: `ENV_POLICY_PROBE_REACHED_JOB_BODY` with
`marker=main-test`.

## 2. Main branch force-reset

Timeline (UTC):

1. `2026-11-28T11:07:03Z` — Actions run `46138341979` records a **push** event
   to `main` at head `ef314750…` (probe commit present on `main`).
2. `2026-11-28T11:08:24Z` — Actions run `46138448953` records a **push** event
   to `main` at head `17f126e…` (pre-probe tip restored).

Independent confirmation that the probe commit is no longer on `main`:

- `git merge-base --is-ancestor ef314750 origin/main` → not an ancestor.
- GitHub compare `ef314750...17f126e` → status `behind`, `ahead_by: 0`,
  merge base `17f126e…` (the tip moved back to the parent without a revert
  commit).

`origin/main` currently points at `17f126edd44a0b216cd31d5e25170e4f9949783c`.

## 3. GHCR publication in runs `46138341979` and `46138448953`

Both runs used the then-current main workflow name
**Build and Publish Docker Image**, which granted `packages: write` and
executed `docker login` / `docker push` for non-PR events.

### Run `46138341979` — probe tree publication

| Field | Value |
| --- | --- |
| URL | https://github.com/uniskela/baikal-vdirsyncer/actions/runs/46138341979 |
| Event | `push` to `main` |
| Head SHA | `ef314750abf8bdd2a99ef648e81a6a6c1beee69b` |
| Conclusion | success |
| Publish steps | Login to GHCR; Publish commit image; Publish latest |

Published tags and digests from the run log:

| Tag | Digest |
| --- | --- |
| `ghcr.io/uniskela/baikal-vdirsyncer:sha-ef314750abf8bdd2a99ef648e81a6a6c1beee69b` | `sha256:27e739a3e224d416879b3c78a0d75b078be71adcfc7867b566674a655b939649` |
| `ghcr.io/uniskela/baikal-vdirsyncer:latest` | `sha256:27e739a3e224d416879b3c78a0d75b078be71adcfc7867b566674a655b939649` |

### Run `46138448953` — replacement publication after force-reset

| Field | Value |
| --- | --- |
| URL | https://github.com/uniskela/baikal-vdirsyncer/actions/runs/46138448953 |
| Event | `push` to `main` |
| Head SHA | `17f126edd44a0b216cd31d5e25170e4f9949783c` |
| Conclusion | success |
| Publish steps | Login to GHCR; Publish commit image; Publish latest |

Published tags and digests from the run log:

| Tag | Digest |
| --- | --- |
| `ghcr.io/uniskela/baikal-vdirsyncer:sha-17f126edd44a0b216cd31d5e25170e4f9949783c` | `sha256:1ac238cb162ddf34e86984eae948c504130f06c70babeb88e9d01541b6366c15` |
| `ghcr.io/uniskela/baikal-vdirsyncer:latest` | `sha256:1ac238cb162ddf34e86984eae948c504130f06c70babeb88e9d01541b6366c15` |

## 4. Previous and replacement image digests

| Role | Source | Image digest for `latest` / matching commit tag |
| --- | --- | --- |
| Previous (pre-probe) publication of `17f126e` | Run `46132993367` (push to `main` at `2026-11-28T09:59:17Z`) | `sha256:43a3308a9cfde22333c127325b71edaff5d5817d5dff876a4bcd1cd684b4de10` |
| Unauthorized probe publication | Run `46138341979` | `sha256:27e739a3e224d416879b3c78a0d75b078be71adcfc7867b566674a655b939649` |
| Replacement after force-reset | Run `46138448953` | `sha256:1ac238cb162ddf34e86984eae948c504130f06c70babeb88e9d01541b6366c15` |

Notes:

- The pre-probe and post-reset publications both claim source commit
  `17f126e`, but the OCI digests differ (`43a3308a…` vs `1ac238cb…`) because
  each run rebuilt and re-pushed rather than re-tagging an immutable digest.
- The probe image digest `27e739a3…` remains in GHCR under
  `sha-ef314750…` unless separately deleted (not done here).
- `latest` currently reflects the replacement digest `1ac238cb…` per run
  `46138448953`.

## 5. Release environment and secret configuration changes

Observed configuration (names and timestamps only; secret values not read):

| Item | Evidence |
| --- | --- |
| Environment `release` created | GitHub Environments API: `created_at` / `updated_at` `2026-11-28T11:01:15Z`, id `28842590724` |
| Deployment branch policy | Custom branch policy allowing `main` only (`deployment-branch-policies` total_count 1, name `main`) |
| Protection rules | Branch policy rule present; `can_admins_bypass: true` |
| Repository secret `RELEASE_SIGNING_KEY` | Listed by `gh secret list`; updated `2026-11-28T11:15:27Z` |
| Environment secret `RELEASE_APPROVAL` (env `release`) | Listed by `gh secret list --env release`; updated `2026-11-28T11:15:28Z` |

Relative order:

1. `release` environment created (`11:01:15Z`).
2. Probe commit authored / pushed (`11:06:42Z` / run `46138341979` at `11:07:03Z`).
3. Secrets `RELEASE_SIGNING_KEY` and `RELEASE_APPROVAL` recorded (`11:15:27Z`–`11:15:28Z`).

These settings were **not** modified while producing this report.

## 6. Forensic PR #2 candidate (preserved)

| Field | Value |
| --- | --- |
| Candidate SHA | `3015217917e48e889d9b9e8b9e2ddb6e199d2297` |
| Git tag | `forensic/pr2-candidate-3015217` |
| Passing validation run | https://github.com/uniskela/baikal-vdirsyncer/actions/runs/46146306151 |
| Scope at that tip | Full release-promotion design (deferred; not merged) |

That tip remains available for independent forensic review. Subsequent
publication-freeze commits on the PR branch supersede it as the merge
candidate without deleting the tagged object.
