# Release procedure

**Status: publication frozen.**

GHCR publication from this repository is deliberately disabled. There is no
active release or promotion workflow. Validation CI builds, tests and audits
images and uploads audit reports only.

## Source-only v0.1.0

The v0.1.0 release is **source-only**: users build `linux/amd64` locally from
the annotated `v0.1.0` tag. That tag must point at the final merged source tip
that includes the release documentation (runtime baseline
`45ec6404a064de4eb67cbd0d00617442ed82c2b4` plus those docs)—not at `45ec640`
alone. Do not push images, change repository visibility, or delete Actions
artifacts without separate approval. Checklist:
[source-release-v0.1.0.md](source-release-v0.1.0.md).

See:

- `docs/publication-status.md` — what CI is and is not allowed to publish
- `docs/authorization-deviations.md` — preserved evidence of prior deviations

A separate, explicitly authorised publication design may replace this freeze
later. Vulnerability waivers and release-authorisation mechanisms are out of
scope for the freeze revision.
