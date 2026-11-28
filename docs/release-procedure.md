# Release procedure

This document describes how a reviewed image is published to GHCR, who
authorises it, what the gate actually protects against, and what a maintainer
must configure in the repository.

Ordinary repository changes never publish a container tag. Building, testing
and auditing are separate from publication, and publication happens only
through the `Release Image` workflow after explicit maintainer
authorisation.

## What publishes what

| Event | Workflow | Registry effect |
| --- | --- | --- |
| Pull request to `main` | `Build, Test and Audit Image` | **None.** The workflow holds `contents: read` and no package permission of any kind, so it cannot write to the registry. |
| Push to `main` | `Build, Test and Audit Image` | **None.** The workflow builds, tests, audits and uploads an artifact. It performs no registry write. |
| Push of a `v*` tag | — | **None.** The build workflow does not trigger on tags, so a version tag cannot bypass the release gate. |
| `workflow_dispatch` of `Release Image` | `Release Image` | Publishes the reviewed image to the requested version tag, and to `latest` only when explicitly requested and approved. |

The build workflow never logs in to a registry and never runs `docker push`.

## How the image reaches the registry

The image that was built and tested is kept as a tar archive artifact
together with its audit evidence. The release workflow publishes **that
archive**. It never rebuilds the image, so the bytes that are published are
the bytes that were tested.

The OCI manifest digest is the identity of the image. It is read out of the
archive, and the archive stores its manifest as a blob named by the
manifest's own SHA256, so the digest is recoverable from the archive alone
and verifiable: the digest of the manifest bytes must equal the name the
blob is stored under. `scripts/oci_identity.py` performs that check and
refuses any archive whose contents do not match the digest they claim.

The archive is published in two steps. It is first pushed under a candidate
tag, which is what puts the reviewed image into the registry, because a
digest can only be promoted once the registry holds it. The digest is then
promoted to the release tag. The candidate tag is a staging handle and is
never used as the identity.

### Why a digest and not a tag

A tag is a mutable pointer. Pushing a different image to an existing tag
silently replaces what the tag resolves to, and rebuilding the same commit
can produce a different image, because the build depends on mutable inputs
such as the package index. A digest is content addressed, so it identifies
one exact set of bytes.

The `sha-<commit>` candidate tag is therefore only a lookup handle. It is
never used as the identity, and the release workflow re-asserts the
**approved digest** against the registry after publishing rather than
comparing against the candidate tag.

## Threat model and limitations

This section states plainly what the gate does and does not protect against.

### What the gate does protect against

* An ordinary merge to `main` publishes nothing. The build workflow cannot
  write to the registry at all.
* A pull request publishes nothing and cannot obtain package write
  authority.
* A version tag published by anyone, including a maintainer, publishes
  nothing and cannot bypass the gate.
* An image that was never built by the reviewed workflow, or that differs
  from the reviewed image, cannot be published. The archive is verified
  against the approved digest before anything is pushed, and the registry
  is read back afterwards.
* An image with unresolved `HIGH` or `CRITICAL` vulnerability findings
  cannot be published, unless the maintainer records an explicit waiver
  that names the severity and the exact number of findings it covers.
* A release tag that already exists is not overwritten.
* `latest` is moved only on an explicit request that the approval covers.

### What the gate does not protect against

* **There is no two person approval.** GitHub environment required
  reviewers and wait timers are not available on this repository's plan
  (see [Plan limitations](#plan-limitations)), so GitHub cannot gate the
  deployment on a second person. The authorisation here is a single
  maintainer authorisation. It is a deliberate, documented limitation of
  the plan, not an oversight.

* **The approval secret is not an independent trust root.** The approval is
  an HMAC over the commit, digest, tag and latest decision, keyed by a key
  that the workflow can read. Any code that runs in the workflow could
  compute it. The approval therefore proves that *the party that ran the
  release* possessed the key and intended this specific release. It does
  not prove that a second, independent party agreed.

* **The evidence bundle is not signed.** It carries checksums, not a
  signature. A signing key held as a repository secret is readable by
  workflow code, so a signature over the bundle would prove only that the
  forger had the key. The bundle instead rests on the OCI manifest digest
  (derived from the image content and verified against the archive), the
  SHA256 checksums of the audit reports, and the GitHub artifact identity
  that records the run, workflow and commit.

* **The artifact store and the workflow are the trust boundary.** Anyone
  who can modify the workflow file or write to the artifact store can
  substitute a different image, and the approval would then be computed
  over that substituted image. The workflow file is compared against the
  copy on `main` before publishing, and the environment's deployment
  branch policy refuses deployments from any ref other than `main`, which
  prevents a branch's copy of the workflow from being used. Neither control
  protects against a change merged into `main` itself.

* **Build reproducibility is not assumed.** The published image is the
  archived artifact, so a rebuild is never published. But the image built
  by CI is not reproducible from the commit alone, because the build
  depends on mutable external inputs. The digest recorded in the evidence
  is the identity of the image that was actually built and tested, not a
  prediction of what a future build would produce.

## Required maintainer configuration

These settings are required before a release can be published. They are
repository or environment settings, not files in the repository, and they are
not created by the workflows themselves.

### 1. The `release` environment

The environment must exist and must restrict deployments to the `main`
branch. A deployment from any other ref must be refused by GitHub before
the publish job body runs.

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

The publish job asserts this configuration at run time and fails closed if
the `main` branch policy is missing, so a misconfigured environment is
detected rather than silently allowing any ref.

### 2. Secrets

| Secret | Scope | Purpose |
| --- | --- | --- |
| `RELEASE_SIGNING_KEY` | Repository | Computes the approval value. It is a key, not an authorisation, so it is available to CI. |
| `RELEASE_APPROVAL` | `release` environment | The authorisation for one specific release. Being an environment secret, it is not present in the workflow event payload and cannot be read from the run metadata. |

```bash
gh secret set RELEASE_SIGNING_KEY --repo OWNER/REPO
gh secret set RELEASE_APPROVAL --env release --repo OWNER/REPO
```

`RELEASE_SIGNING_KEY` is a high entropy random value:

```bash
openssl rand -hex 32
```

### 3. Branch and tag protection

Branch protection and tag rulesets should be enabled so that `main` cannot
be pushed to directly and version tags cannot be created outside the
release procedure. See [Plan limitations](#plan-limitations) for the current
availability of these features in this repository.

## Publishing a release

### Step 1: Merge the change and let CI build it

Merge the reviewed change into `main`. The `Build, Test and Audit Image`
workflow runs the secret scan, unit tests, Compose validation, the container
build, the Baïkal provisioning smoke test, the local DAV and ICS test, the
vdirsyncer version check, the vulnerability and licence scan, and the SBOM
generation. It then uploads the candidate artifact.

The workflow fails if any check fails. No artifact is produced for a failed
build.

### Step 2: Review the evidence

Download the `release-candidate-<commit>` artifact and review the
vulnerability findings, the licence report, the SBOM and the provenance
record. The findings must show no unresolved `HIGH` or `CRITICAL`
vulnerabilities; the release workflow refuses to publish an image that has
any.

Note the digest of the image in the artifact: `release-evidence.json`
records it as `image_digest`, and `image-identity.json` records it as
`manifest_digest`.

### Step 3: Compute the approval

The approval authorises exactly one commit, digest, tag, latest decision and
vulnerability waiver. Compute it with the release signing key:

```bash
printf '%s' "<commit-sha>:<sha256-digest>:<tag>:<true|false>:<waiver>" \
  | openssl dgst -sha256 -hmac "<RELEASE_SIGNING_KEY>" \
  | awk '{print $2}'
```

The tag is empty when no version tag is published. The `true|false` field
says whether `latest` should be moved. The waiver is empty when no
vulnerability findings are being waived, and otherwise looks like
`HIGH:7`, naming the severity and the exact number of findings covered.

The waiver matters because the current image carries findings. The build
that produced the reviewed artifact reported 7 `HIGH` findings and 7
`MEDIUM` findings, all in the base image's packages: `musl`, `musl-utils`,
`msgpack`, `setuptools` and `urllib3`. These are pre-existing, they are not
caused by this workflow, and they are present in the image that the
maintainer already runs. Without a waiver the release is refused, which is
the intended behaviour. The waiver is a conscious decision to publish an
image that is known to carry those findings, it is recorded in the approval
and it is bound to that exact set of findings.

Then store it as the approval secret:

```bash
gh secret set RELEASE_APPROVAL --env release --repo OWNER/REPO
```

Because the approval is bound to the commit, the digest, the tag, the
latest decision and the waiver, an approval captured for one release cannot
be used for another.

### Step 4: Dispatch the release workflow

```bash
gh workflow run release.yml --repo OWNER/REPO --ref main \
  -f image_digest="sha256:<digest>" \
  -f expected_sha="<commit-sha>" \
  -f build_run_id="<run id>" \
  -f tag=v1.2.3 \
  -f promote_latest=true \
  -f vulnerability_waiver="HIGH:7"
```

The workflow must be dispatched from `main`. The `release` environment
refuses deployments from any other ref, and the workflow additionally checks
the dispatched ref and compares the workflow file against the copy on
`main`.

### Step 5: Confirm the result

The publish job reads the registry back after publishing and fails if any
published tag does not resolve to the approved digest. Confirm
independently:

```bash
gh run list --workflow release.yml --repo OWNER/REPO
```

## What the release workflow refuses to do

The workflow fails closed. Each of these aborts the run before or instead
of publishing:

- The dispatch does not come from `main`.
- The `release.yml` executed differs from the reviewed copy on `main`.
- `image_digest` is not `sha256:` followed by 64 hex characters.
- `expected_sha` is not a 40 character commit SHA.
- `build_run_id` is not a numeric run id.
- `tag` is not a `vMAJOR.MINOR.PATCH` version.
- The referenced run is not a successful push run of the build workflow for
  the reviewed commit.
- The candidate artifact is missing, unreadable, or does not contain the
  image archive and the evidence bundle.
- The evidence bundle names a different image or a different commit.
- The evidence manifest does not match its recorded checksum.
- An audit report is missing or does not match its recorded checksum.
- The image archive does not match its recorded checksum, or does not hold
  the approved image.
- The image has an unresolved `HIGH` or `CRITICAL` vulnerability.
- The `release` approval secret is missing.
- The approval does not cover this commit, digest, tag, latest decision and
  waiver.
- The release signing key is missing.
- The image has unresolved `HIGH` or `CRITICAL` findings and no matching
  waiver was supplied, or the waiver does not match the findings.
- The `release` environment does not enforce the `main` branch policy.
- The version tag already exists in the registry.
- After publishing, a published tag does not resolve to the approved digest.

## Moving `latest`

`latest` is only moved when `promote_latest` is explicitly set to `true` on
the dispatch **and** the approval covers that decision. An ordinary version
release does not move it, and no other workflow in the repository writes to
`latest` at all.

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
  authorisation in this procedure is a single maintainer authorisation,
  bound to one specific release.
- Branch and tag protection must be configured manually once the repository
  plan or visibility allows it. Until then, the deployment branch policy on
  the `release` environment is the only ref restriction that GitHub enforces.
- The `latest` tag cannot be made immutable in the registry. Protection
  comes from the fact that exactly one job in the repository holds
  `packages: write`, and that job only moves `latest` on explicit request.

If the repository is later made public, or the plan is upgraded to GitHub
Pro, the recommended changes are:

1. Add a required reviewer to the `release` environment and keep the branch
   policy. This converts the single maintainer authorisation into a two
   person approval without changing the workflows.
2. Enable branch protection on `main` requiring the
   `Build, Test and Audit Image` workflow to pass, and requiring a pull
   request.
3. Enable a tag ruleset restricting `v*` tag creation to maintainers.

## Verifying the gate locally

The gate can be exercised end to end against a disposable registry, without
touching the real package:

```bash
docker run -d --name release-test -p 5599:5000 registry:2
bash scripts/e2e-release-gate.sh localhost:5599
```

The harness builds a candidate, produces the evidence bundle, verifies it,
exercises each refusal, publishes the reviewed image by digest and confirms
the registry serves the approved digest.

## Probe-related changes to repository settings

While designing this gate, a temporary probe workflow was used to confirm
that the environment deployment branch policy is actually enforced. It was
dispatched against the `release` environment from `main` and from another
branch, and the branch dispatch was observed to fail with an empty step
list.

The changes made to repository settings during that investigation were:

- **Created** the `release` environment. It is still required and is
  described above. It is not removed.
- **Added** the deployment branch policy allowing only `main`. It is still
  required and is described above. It is not removed.
- **Added** the repository secret `RELEASE_SIGNING_KEY` and the environment
  secret `RELEASE_APPROVAL`. The approval secret was set to the placeholder
  value `pending` during the investigation and must be replaced with a real
  approval before the first release.
- **Created and then deleted** a temporary workflow named
  `env-policy-probe.yml`. It is no longer present in the repository. The
  `main` branch was restored to `17f126e` after the probe, and the branch
  protection and ruleset state was never changed because those features are
  unavailable on this plan.

No other repository setting was changed. Repository visibility, the
existing GHCR package and its tags were not touched.
