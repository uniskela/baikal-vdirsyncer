# Release procedure

This document describes how a reviewed image is published to GHCR, who
authorises it, and what a maintainer must configure in the repository.

Ordinary repository changes never publish a container tag. Building, testing
and auditing are separate from publication, and publication happens only
through the `Release Image` workflow after explicit maintainer authorisation.

## What publishes what

| Event | Workflow | Registry effect |
| --- | --- | --- |
| Pull request to `main` | `Build and Validate Image` | None. The pull request job holds `contents: read` only and never receives `packages: write`. |
| Push to `main` | `Build and Validate Image` | Publishes the immutable candidate tag `sha-<commit>` only. No version tag. No `latest`. |
| Push of a `v*` tag | — | Nothing. The build workflow does not trigger on tags, so a version tag cannot bypass the release gate. |
| `workflow_dispatch` of `Release Image` | `Release Image` | Promotes the reviewed digest to the requested version tag, and to `latest` only when explicitly requested. |

The `sha-<commit>` candidate tag is content addressed. Re-staging the same
commit produces the same digest, so the tag identifies the exact bytes that
were built, tested and audited.

## Required maintainer configuration

These settings are required before a release can be published. They are
repository or environment settings, not files in the repository, and they are
not created by the workflows themselves.

### 1. The `release` environment

The environment must exist and must restrict deployments to the `main`
branch. A deployment from any other ref must be refused by GitHub before the
publish job body runs.

```bash
# Create the environment (idempotent).
gh api --method PUT repos/OWNER/REPO/environments/release

# Allow deployments from main only.
gh api --method POST repos/OWNER/REPO/environments/release/deployment-branch-policies \
  --input - <<'JSON'
{"name":"main","type":"branch"}
JSON
```

Verify the configuration:

```bash
gh api repos/OWNER/REPO/environments/release \
  --jq '{protection_rules, deployment_branch_policy}'
gh api repos/OWNER/REPO/environments/release/deployment-branch-policies \
  --jq '.branch_policies'
```

The publish job asserts this configuration at run time and fails closed if the
`main` branch policy is missing, so a misconfigured environment is detected
rather than silently allowing any ref.

### 2. Secrets

Two secrets are required. They are deliberately split by role.

| Secret | Scope | Purpose |
| --- | --- | --- |
| `RELEASE_SIGNING_KEY` | Repository | Signs the release evidence manifest during CI and verifies the maintainer's approval. This is a key, not an authorisation, so it is available to the CI build. |
| `RELEASE_APPROVAL` | `release` environment | The maintainer's authorisation for one specific commit and digest. Being an environment secret, it is not present in the workflow event payload and cannot be read from run metadata. |

Create them:

```bash
gh secret set RELEASE_SIGNING_KEY --repo OWNER/REPO
gh secret set RELEASE_APPROVAL --env release --repo OWNER/REPO
```

`RELEASE_SIGNING_KEY` is a high entropy random value. Generate one with:

```bash
openssl rand -hex 32
```

### 3. Branch and tag protection

Branch protection and tag rulesets should be enabled so that `main` cannot be
pushed to directly and version tags cannot be created outside the release
procedure. See [Plan limitations](#plan-limitations) below for the current
availability of these features in this repository.

## Publishing a release

### Step 1: Merge the change and let CI build it

Merge the reviewed change into `main`. The `Build and Validate Image`
workflow runs the secret scan, unit tests, Compose validation, the container
build, the synthetic CalDAV integration test, the local DAV and ICS test, the
vulnerability and licence scan, and the SBOM generation. It then stages the
result in the registry as `sha-<commit>`.

The workflow fails if any check fails. Nothing is staged for a failed build.

### Step 2: Review the evidence

Download the `release-audit-<commit>` artifact from the build run and review
the vulnerability findings, the licence report, the SBOM and the provenance
record. The findings must show no unresolved `HIGH` or `CRITICAL`
vulnerabilities; the release workflow refuses to publish an image that has
any.

### Step 3: Compute the approval

The approval authorises exactly one commit and one digest. Compute it with
the release signing key:

```bash
printf '%s' "<commit-sha>:<sha256-digest>" \
  | openssl dgst -sha256 -hmac "<RELEASE_SIGNING_KEY>" \
  | awk '{print $2}'
```

The digest is the registry manifest digest of the staged candidate tag, which
the registry reports for `sha-<commit>`. It is also recorded in the
`release-evidence-<commit>` artifact as `image_digest`.

Then store it as the approval secret:

```bash
gh secret set RELEASE_APPROVAL --env release --repo OWNER/REPO
```

Because the approval is bound to the commit and the digest, an approval
captured for one image cannot be used to publish a different image.

### Step 4: Dispatch the release workflow

```bash
gh workflow run release.yml --repo OWNER/REPO --ref main \
  -f image_digest="sha256:<digest>" \
  -f expected_sha="<commit-sha>" \
  -f tag=v1.2.3 \
  -f promote_latest=true
```

The workflow must be dispatched from `main`. The `release` environment refuses
deployments from any other ref, and the workflow additionally checks the
dispatched ref and compares the workflow file against the copy on `main`.

### Step 5: Confirm the result

The publish job reads the registry back after publishing and fails if the
published tag does not resolve to the reviewed digest. Confirm independently:

```bash
gh api repos/OWNER/REPO/environments/release/deployment-branch-policies \
  --jq '.branch_policies'
gh run list --workflow release.yml --repo OWNER/REPO
```

## What the release workflow refuses to do

The workflow fails closed. Each of these aborts the run before or instead of
publishing:

- The dispatch does not come from `main`.
- The `release.yml` executed differs from the reviewed copy on `main`.
- `image_digest` is not `sha256:` followed by 64 hex characters.
- `expected_sha` is not a 40 character commit SHA.
- `tag` is not a `vMAJOR.MINOR.PATCH` version.
- The `release` approval secret is missing.
- The approval does not match the commit and digest being promoted.
- The release signing key is missing.
- No successful build run exists for the commit.
- The release evidence artifact for the commit is missing or unreadable.
- The evidence manifest does not match the requested digest or commit.
- The evidence signature does not verify.
- A referenced audit artefact is missing or has been modified.
- The image has an unresolved `HIGH` or `CRITICAL` vulnerability.
- The `release` environment does not enforce the `main` branch policy.
- The registry does not serve the reviewed digest for the candidate tag.
- The version tag already exists in the registry.
- After publishing, a published tag does not resolve to the reviewed image.

### A note on manifest digests

The promotion pulls the reviewed image by digest and re-tags it, so the bytes
published are the bytes that were built and audited. The registry is then
queried for the published tag and for the reviewed candidate tag, and the two
readings must agree.

The comparison is made between two registry readings rather than against a
literal digest string, because a registry may re-serialise a manifest into a
different schema. When that happens the digest of the served representation
differs from the digest that was pushed even though the image content is
identical, and a comparison against the literal pushed digest would report a
false failure. Comparing the two tags as the same registry serves them still
proves that the promotion published the reviewed image rather than another
one.

Two further registry behaviours were confirmed against a live registry and are
relevant to any change in this area:

- `docker push image@sha256:...` fails with `cannot push a digest reference`.
  The promotion pulls by digest and re-tags instead.
- `docker buildx imagetools create` without `--prefer-index=false` wraps a
  single platform image in a new manifest list and publishes a **different**
  digest. `--prefer-index=false` is therefore required.

## Moving `latest`

`latest` is only moved when `promote_latest` is explicitly set to `true` on
the dispatch. An ordinary version release does not move it, and no other
workflow in the repository writes to `latest` at all.

## Plan limitations

The following GitHub features are **not available** for this repository on
its current plan. This was verified against the GitHub API, not assumed, and
it determines the shape of the gate above.

| Feature | Availability | Evidence |
| --- | --- | --- |
| Environment required reviewers | Not available | `PUT /environments/release` with reviewers returns HTTP 422 "Please ensure the billing plan supports the required reviewers protection rule". |
| Environment wait timer | Not available | The same endpoint returns HTTP 422 for the wait timer rule. |
| Branch protection | Not available | `GET /branches/main/protection` returns HTTP 403 "Upgrade to GitHub Pro or make this repository public". |
| Repository rulesets and tag rulesets | Not available | `GET /rulesets` returns the same HTTP 403. |
| Environment deployment branch policy | **Available** | The policy is created and enforced. A `workflow_dispatch` from a non-matching branch fails with an empty step list, so the job body never runs, while the same dispatch from `main` completes. |
| Repository and environment secrets | **Available** | Used for the release signing key and the approval. |

Consequences for this repository:

- There is no GitHub-native two person approval for deployments. The
  authorisation in this procedure is provided by the maintainer's approval
  secret, which is bound to one specific commit and digest.
- Branch and tag protection must be configured manually once the repository
  plan or visibility allows it. Until then, the deployment branch policy on
  the `release` environment is the only ref restriction that GitHub enforces.
- The `latest` tag cannot be made immutable in the registry. Protection
  comes from the fact that exactly one job in the repository holds
  `packages: write`, and that job only moves `latest` on explicit request.

If the repository is later made public, or the plan is upgraded to GitHub
Pro, the recommended changes are:

1. Add a required reviewer to the `release` environment and keep the branch
   policy.
2. Enable branch protection on `main` requiring the
   `Build and Validate Image` workflow to pass, and requiring a pull request.
3. Enable a tag ruleset restricting `v*` tag creation to maintainers.
4. Add the `latest` drift check described below.

## Optional hardening for a future plan

A scheduled workflow with `packages: read` can re-read the `latest` tag and
raise an alert if it resolves to a digest that was never approved. This is
not implemented in this repository because the environment branch policy and
the single `packages: write` job already bound the tag movement, and the
extra workflow would add no enforceable control on the current plan.
