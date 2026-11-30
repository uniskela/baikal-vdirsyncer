# Source-only v0.1.0 release readiness

**Pinned main revision:** `45ec6404a064de4eb67cbd0d00617442ed82c2b4`  
**Release form:** source repository only (local Docker build).  
**Supported architecture:** `linux/amd64` only.  
**GHCR publication:** frozen — no image push from current CI.

This checklist reuses existing security reviews (Stage 1 transport, publication
freeze, Stage 2B dependencies, Stage 2A runtime) and CI evidence on that SHA.
It is not a new comprehensive audit.

## Readiness checklist

| Item | Status | Evidence |
| --- | --- | --- |
| Main tip is `45ec640` | Done | Merge of PR #3; post-merge CI [46421604469](https://github.com/uniskela/baikal-vdirsyncer/actions/runs/46421604469) success |
| Publication freeze intact | Done | No registry login/push; `contents: read` only; `test_publication_freeze` green; [docs/publication-status.md](publication-status.md) |
| Local AMD64 build documented | Done | README quick start: `docker build --platform linux/amd64` + `compose up --pull never` |
| Credential file mounts documented | Done | README + [runtime-hardening.md](runtime-hardening.md); UID `10001` permissions |
| Install without private GHCR | Done | No `docker login` / `read:packages` required for v0.1.0 |
| Update path without registry pull | Done | README: rebuild from reviewed commit, recreate services |
| Secrets scan (history + tip) | Done | Gitleaks on `45ec640`: no leaks; tracked-tree heuristic clean (test fixture env assignment only) |
| Source licensing / notices | Done | [LICENSE](../LICENSE) (MIT bridge); [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md); [licenses/vdirsyncer.txt](../licenses/vdirsyncer.txt) |
| Trivy on merge SHA | Done | Post-merge audit: **0** vulnerability findings |
| AMD64-only support statement | Done | README + this document; ARM not a supported release target |
| Historical full-image Actions artifacts identified | **Pending operator approval to delete** | See below — **do not delete without approval** |
| Tag `v0.1.0` / public visibility | **Not done here** | Requires separate approval; do not change visibility or publish from this PR |

## Historical full-image Actions artifacts (removal candidates)

These unexpired artifacts are ~79 MiB each and were uploaded by pre-freeze
`release-candidate-*` workflows that stored a full image archive. They should be
removed **before** making the repository or Actions history more widely visible.
**Deletion is not performed by this PR.**

| Artifact id | Name | Created (UTC) | Workflow run |
| --- | --- | --- | --- |
| `15264090269` | `release-candidate-8a59d5471c480d2f5d0b2c5bbf498dae320c8d1d` | 2026-11-28T12:40:09Z | [46145683089](https://github.com/uniskela/baikal-vdirsyncer/actions/runs/46145683089) |
| `15263517261` | `release-candidate-a45550eca92412f32d374360e8978411f5603ae5` | 2026-11-28T12:37:28Z | [46145481050](https://github.com/uniskela/baikal-vdirsyncer/actions/runs/46145481050) |
| `15263234699` | `release-candidate-31036a2181863de338d42113522ab8ba627f6a7a` | 2026-11-28T12:47:39Z | [46146306151](https://github.com/uniskela/baikal-vdirsyncer/actions/runs/46146306151) |

Current `release-audit-*` artifacts are small report bundles (findings, SBOM,
checksums), not full images. They may remain for evidence.

Also review residual freeze risks in [publication-status.md](publication-status.md)
(historical workflow re-runs, tag pushes to pre-freeze commits, GHCR ACL).

## Operator steps after merge (out of scope for automation)

1. Approve and delete the three `release-candidate-*` artifacts above.
2. Confirm GHCR package remains private / non-public for v0.1.0.
3. Optionally create an annotated `v0.1.0` tag pointing at `45ec640` (tag push
   must not target pre-freeze commits that still contain publish workflows).
4. Only then consider repository visibility changes.

## Related docs

- [publication-status.md](publication-status.md) — freeze behaviour
- [release-procedure.md](release-procedure.md) — no active promotion path
- [dependency-hardening.md](dependency-hardening.md) — Stage 2B inventory
- [runtime-hardening.md](runtime-hardening.md) — Stage 2A runtime controls
- [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) — redistribution boundary
