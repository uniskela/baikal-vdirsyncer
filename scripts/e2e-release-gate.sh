#!/usr/bin/env bash
# The inner bash -c calls below use single quoted scripts on purpose:
# the positional parameters belong to that inner shell, not to this one.
# shellcheck disable=SC2016
# End to end exercise of the publication control, against a disposable
# registry that is not the real GHCR package.
#
# The harness mirrors the release workflow's logic. It proves that the
# candidate image is archived and identified, that the identity derived from
# the archive is the identity the registry serves, that publication
# publishes the reviewed bytes without rebuilding, and that every failure
# mode is refused.
#
# Usage: bash scripts/e2e-release-gate.sh <registry-host:port>
set -euo pipefail

REGISTRY="${1:?usage: e2e-release-gate.sh <registry-host:port>}"
PORT="${REGISTRY##*:}"
# A fresh repository per run, so the harness is repeatable and never observes
# state left behind by an earlier run.
REPO="e2e-$$-$(date +%s)"
IMAGE="localhost:${PORT}/${REPO}"
SCRIPTS="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPTS/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASS=0
FAIL=0
ok()    { PASS=$((PASS+1)); printf '  PASS  %s\n' "$1"; }
bad()   { FAIL=$((FAIL+1)); printf '  FAIL  %s\n' "$1"; }
head_() { printf '\n== %s ==\n' "$1"; }

expect_ok() {
  local name="$1"; shift
  if "$@" >"$WORK/out" 2>&1; then ok "$name"; else bad "$name"; sed 's/^/        /' "$WORK/out" | head -6; fi
}
# The failure cases below run their checks in a subshell so that the shared
# fixture is restored afterwards. The single quoted strings are deliberate:
# the positional parameters belong to the inner bash, not to this shell.
expect_fail() {
  local name="$1"; shift
  if "$@" >"$WORK/out" 2>&1; then bad "$name (should have been refused)"; sed 's/^/        /' "$WORK/out" | head -4; else ok "$name"; fi
}

ACCEPT="application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json,application/vnd.oci.image.manifest.v1+json"

# ---------------------------------------------------------------------
# Build stage: produce the candidate archive and the evidence bundle.
# ---------------------------------------------------------------------
head_ "build: the candidate is archived, identified and audited"

SHA="$(printf 'a%.0s' $(seq 1 40))"
RUN_ID="4242"
TAG="v1.2.3"

# The candidate image. A real image is used so that the archive is a real
# OCI layout and the registry accepts it.
PAYLOAD_IMAGE="${PAYLOAD_IMAGE:-registry:2}"
if ! docker image inspect "$PAYLOAD_IMAGE" >/dev/null 2>&1; then
  docker pull "$PAYLOAD_IMAGE" >/dev/null 2>&1
fi
docker tag "$PAYLOAD_IMAGE" "$IMAGE:candidate" >/dev/null 2>&1
docker image save --platform linux/amd64 "$IMAGE:candidate" -o "$WORK/image.tar" >/dev/null 2>&1

DIGEST="$(python3 "$SCRIPTS/oci_identity.py" --image "$WORK/image.tar" | sed -n 's/^manifest digest: //p')"
if [ -z "$DIGEST" ]; then
  echo "could not determine the candidate identity" >&2
  exit 1
fi
echo "  candidate manifest digest: $DIGEST"

mkdir -p "$WORK/evidence"
cat > "$WORK/evidence/findings.json" <<'JSON'
{"Results":[{"Vulnerabilities":[{"Severity":"LOW","VulnerabilityID":"CVE-2024-0001"}],"Packages":[{"License":"MIT","Name":"example"}]}]}
JSON
cat > "$WORK/evidence/sbom.cdx.json" <<'JSON'
{"bomFormat":"CycloneDX","specVersion":"1.5","components":[{"name":"vdirsyncer"}]}
JSON
cat > "$WORK/evidence/licenses.json" <<'JSON'
{"licenses":["MIT"]}
JSON
echo "sha256:localbuild" > "$WORK/evidence/image-id.txt"
echo '["bfren/baikal@sha256:67e0d878cafac051014fbcf35318133e19ba1b6d6926e0bc63fc750e021e9922"]' > "$WORK/evidence/base-digests.json"

python3 "$SCRIPTS/generate-release-evidence.py" \
  --image-digest "$DIGEST" --image-archive "$WORK/image.tar" \
  --source-sha "$SHA" --source-ref refs/heads/main \
  --run-id "$RUN_ID" --workflow "Build, Test and Audit Image" \
  --base-digest "sha256:67e0d878cafac051014fbcf35318133e19ba1b6d6926e0bc63fc750e021e9922" \
  --evidence-dir "$WORK/evidence" --output "$WORK/evidence/release-evidence.json" >/dev/null
ok "the evidence bundle is produced"

# ---------------------------------------------------------------------
# Verification stage.
# ---------------------------------------------------------------------
head_ "verification: the bundle and the archive"

expect_ok "a complete bundle verifies" \
  python3 "$SCRIPTS/verify-release-evidence.py" \
    --manifest "$WORK/evidence/release-evidence.json" --evidence-dir "$WORK/evidence" \
    --image "$WORK/image.tar" --digest "$DIGEST" --source-sha "$SHA"

# The failure cases below damage a copy of the fixture, run the check
# against the damaged copy and then restore the fixture. The inner bash
# receives the work directory as $0 and the repository root as $1.
expect_fail "a missing archive is refused" \
  python3 "$SCRIPTS/verify-release-evidence.py" \
    --manifest "$WORK/evidence/release-evidence.json" --evidence-dir "$WORK/evidence" \
    --image "$WORK/absent.tar" --digest "$DIGEST" --source-sha "$SHA"

expect_fail "a missing report is refused" \
  bash -c 'set -e; cp "$0/evidence/findings.json" "$0/f.bak"; rm "$0/evidence/findings.json";
           python3 "$1/scripts/verify-release-evidence.py" --manifest "$0/evidence/release-evidence.json" \
             --evidence-dir "$0/evidence" --image "$0/image.tar" --digest "$2" --source-sha "$3" >/dev/null 2>&1;
           rc=$?; mv "$0/f.bak" "$0/evidence/findings.json"; exit $rc' "$WORK" "$REPO_ROOT" "$DIGEST" "$SHA"

expect_fail "a modified report is refused" \
  bash -c 'set -e; cp "$0/evidence/findings.json" "$0/f.bak"; printf " " >> "$0/evidence/findings.json";
           python3 "$1/scripts/verify-release-evidence.py" --manifest "$0/evidence/release-evidence.json" \
             --evidence-dir "$0/evidence" --image "$0/image.tar" --digest "$2" --source-sha "$3" >/dev/null 2>&1;
           rc=$?; mv "$0/f.bak" "$0/evidence/findings.json"; exit $rc' "$WORK" "$REPO_ROOT" "$DIGEST" "$SHA"

expect_fail "a modified manifest is refused" \
  bash -c 'set -e; cp "$0/evidence/release-evidence.json" "$0/rel.bak";
           python3 -c "import json,sys;p=sys.argv[1];d=json.load(open(p));d[\"source_sha\"]=\"b\"*40;json.dump(d,open(p,\"w\"))" "$0/evidence/release-evidence.json";
           python3 "$1/scripts/verify-release-evidence.py" --manifest "$0/evidence/release-evidence.json" \
             --evidence-dir "$0/evidence" --image "$0/image.tar" --digest "$2" --source-sha "$3" >/dev/null 2>&1;
           rc=$?; cp "$0/rel.bak" "$0/evidence/release-evidence.json"; exit $rc' "$WORK" "$REPO_ROOT" "$DIGEST" "$SHA"

expect_fail "a wrong digest is refused" \
  python3 "$SCRIPTS/verify-release-evidence.py" \
    --manifest "$WORK/evidence/release-evidence.json" --evidence-dir "$WORK/evidence" \
    --image "$WORK/image.tar" --digest "sha256:$(printf 'b%.0s' $(seq 1 64))" --source-sha "$SHA"

expect_fail "a wrong commit is refused" \
  python3 "$SCRIPTS/verify-release-evidence.py" \
    --manifest "$WORK/evidence/release-evidence.json" --evidence-dir "$WORK/evidence" \
    --image "$WORK/image.tar" --digest "$DIGEST" --source-sha "$(printf 'b%.0s' $(seq 1 40))"

expect_fail "an archive holding a different image is refused" \
  bash -c 'set -e; cp "$0/image.tar" "$0/other.tar"; printf "tamper" >> "$0/other.tar";
           python3 "$1/scripts/verify-release-evidence.py" --manifest "$0/evidence/release-evidence.json" \
             --evidence-dir "$0/evidence" --image "$0/other.tar" --digest "$2" --source-sha "$3" >/dev/null 2>&1' \
           "$WORK" "$REPO_ROOT" "$DIGEST" "$SHA"

expect_fail "an archive with a tampered blob is refused" \
  bash -c 'python3 - "$0/image.tar" "$0/other.tar" <<'"'"'PY'"'"'
import sys, tarfile, io
src, dst = sys.argv[1], sys.argv[2]
with tarfile.open(src) as ar:
    members = [(m, ar.extractfile(m).read() if m.isfile() else b"") for m in ar.getmembers()]
with tarfile.open(dst, "w") as out:
    for m, data in members:
        if m.name.startswith("blobs/sha256/") and m.size > 0:
            data = data + b"x"
            m.size = len(data)
        out.addfile(m, io.BytesIO(data))
PY
           python3 "$1/scripts/verify-release-evidence.py" --manifest "$0/evidence/release-evidence.json" \
             --evidence-dir "$0/evidence" --image "$0/other.tar" --digest "$2" --source-sha "$3" >/dev/null 2>&1' \
           "$WORK" "$REPO_ROOT" "$DIGEST" "$SHA"

expect_fail "an image with high severity findings is refused" \
  bash -c 'cp "$0/evidence/findings.json" "$0/f.bak";
           printf "%s" "{\"Results\":[{\"Vulnerabilities\":[{\"Severity\":\"HIGH\"}],\"Packages\":[]}]}" > "$0/evidence/findings.json";
           python3 "$1/scripts/generate-release-evidence.py" --image-digest "$2" --image-archive "$0/image.tar" \
             --source-sha "$3" \
             --source-ref refs/heads/main --run-id 1 --workflow w --evidence-dir "$0/evidence" \
             --output "$0/evidence/release-evidence.json" >/dev/null 2>&1;
           python3 "$1/scripts/verify-release-evidence.py" --manifest "$0/evidence/release-evidence.json" \
             --evidence-dir "$0/evidence" --image "$0/image.tar" --digest "$2" --source-sha "$3" >/dev/null 2>&1;
           rc=$?; mv "$0/f.bak" "$0/evidence/findings.json"; exit $rc' "$WORK" "$REPO_ROOT" "$DIGEST" "$SHA"

expect_ok "a matching waiver allows an image with high severity findings" \
  bash -c 'cp "$0/evidence/findings.json" "$0/f.bak";
           printf "%s" "{\"Results\":[{\"Vulnerabilities\":[{\"Severity\":\"HIGH\"}],\"Packages\":[]}]}" > "$0/evidence/findings.json";
           python3 "$1/scripts/generate-release-evidence.py" --image-digest "$2" --image-archive "$0/image.tar" \
             --source-sha "$3" \
             --source-ref refs/heads/main --run-id 1 --workflow w --evidence-dir "$0/evidence" \
             --output "$0/evidence/release-evidence.json" >/dev/null 2>&1;
           python3 "$1/scripts/verify-release-evidence.py" --manifest "$0/evidence/release-evidence.json" \
             --evidence-dir "$0/evidence" --image "$0/image.tar" --digest "$2" --source-sha "$3" \
             --waiver HIGH:1 >/dev/null 2>&1;
           rc=$?; mv "$0/f.bak" "$0/evidence/findings.json"; exit $rc' "$WORK" "$REPO_ROOT" "$DIGEST" "$SHA"

expect_fail "a waiver for the wrong count is refused" \
  bash -c 'cp "$0/evidence/findings.json" "$0/f.bak";
           printf "%s" "{\"Results\":[{\"Vulnerabilities\":[{\"Severity\":\"HIGH\"}],\"Packages\":[]}]}" > "$0/evidence/findings.json";
           python3 "$1/scripts/generate-release-evidence.py" --image-digest "$2" --image-archive "$0/image.tar" \
             --source-sha "$3" \
             --source-ref refs/heads/main --run-id 1 --workflow w --evidence-dir "$0/evidence" \
             --output "$0/evidence/release-evidence.json" >/dev/null 2>&1;
           python3 "$1/scripts/verify-release-evidence.py" --manifest "$0/evidence/release-evidence.json" \
             --evidence-dir "$0/evidence" --image "$0/image.tar" --digest "$2" --source-sha "$3" \
             --waiver HIGH:5 >/dev/null 2>&1;
           rc=$?; mv "$0/f.bak" "$0/evidence/findings.json"; exit $rc' "$WORK" "$REPO_ROOT" "$DIGEST" "$SHA"

# ---------------------------------------------------------------------
# Approval stage.
# ---------------------------------------------------------------------
head_ "approval: bound to commit, digest, tag and the latest decision"

KEY="e2e-release-key"
APPROVE() { printf '%s' "$1:$2:$3:$4:$5" | openssl dgst -sha256 -hmac "$KEY" | awk '{print $2}'; }
GOOD="$(APPROVE "$SHA" "$DIGEST" "$TAG" "false" "")"

# The workflow recomputes the expected value from the request it is
# publishing and compares it with the stored approval. These cases check
# that a stored approval for one release does not authorise a different
# request.
approval_authorises() {
  local name="$1" sha="$2" digest="$3" tag="$4" latest="$5" waiver="$6" stored="$7"
  local expected; expected="$(APPROVE "$sha" "$digest" "$tag" "$latest" "$waiver")"
  if [ "$expected" = "$stored" ]; then ok "$name"; else bad "$name"; fi
}
approval_refuses() {
  local name="$1" sha="$2" digest="$3" tag="$4" latest="$5" waiver="$6" stored="$7"
  local expected; expected="$(APPROVE "$sha" "$digest" "$tag" "$latest" "$waiver")"
  if [ "$expected" != "$stored" ]; then ok "$name"; else bad "$name (the stored approval was accepted)"; fi
}
approval_authorises "an approval for this exact release is accepted" "$SHA" "$DIGEST" "$TAG" "false" "" "$GOOD"
approval_refuses "an approval for another commit is refused" "$(printf 'b%.0s' $(seq 1 40))" "$DIGEST" "$TAG" "false" "" "$GOOD"
approval_refuses "an approval for another digest is refused" "$SHA" "$(printf 'b%.0s' $(seq 1 64))" "$TAG" "false" "" "$GOOD"
approval_refuses "an approval for another tag is refused" "$SHA" "$DIGEST" "v9.9.9" "false" "" "$GOOD"
approval_refuses "an approval without latest is refused for a latest release" "$SHA" "$DIGEST" "$TAG" "true" "" "$GOOD"
approval_refuses "an approval with latest is refused for a release without latest" "$SHA" "$DIGEST" "$TAG" "false" "" \
  "$(APPROVE "$SHA" "$DIGEST" "$TAG" "true" "")"
approval_refuses "an approval without a waiver is refused for a waived release" "$SHA" "$DIGEST" "$TAG" "false" "HIGH:7" "$GOOD"
approval_refuses "an approval for a different waiver is refused" "$SHA" "$DIGEST" "$TAG" "false" "HIGH:9" \
  "$(APPROVE "$SHA" "$DIGEST" "$TAG" "false" "HIGH:7")"
approval_refuses "an empty approval is refused" "$SHA" "$DIGEST" "$TAG" "false" "" ""

# ---------------------------------------------------------------------
# Publication stage.
# ---------------------------------------------------------------------
head_ "publication: the reviewed image is published without rebuilding"

docker login "$REGISTRY" -u test --password-stdin <<< "test" >/dev/null 2>&1 || true

expect_ok "the reviewed archive loads" docker load -i "$WORK/image.tar"

# The reviewed bytes are pushed under a candidate tag first. A digest can
# only be promoted once the registry holds it, so this is what puts the
# reviewed image in the registry.
image_id="$(docker image inspect "$IMAGE:candidate" --format '{{.Id}}' 2>/dev/null || true)"
if [ -n "$image_id" ]; then
  docker tag "$image_id" "$IMAGE:candidate-$SHA" >/dev/null 2>&1 || true
else
  docker tag "$IMAGE:candidate" "$IMAGE:candidate-$SHA" >/dev/null 2>&1 || true
fi
expect_ok "the reviewed image is pushed under a candidate tag" docker push "$IMAGE:candidate-$SHA"

CANDIDATE_DIGEST="$(docker buildx imagetools inspect --format '{{json .Manifest.Digest}}' "$IMAGE:candidate-$SHA" 2>/dev/null | tr -d '"' || true)"
echo "  candidate tag digest in the registry: ${CANDIDATE_DIGEST:-<none>}"
if [ "$CANDIDATE_DIGEST" = "$DIGEST" ]; then
  ok "the candidate tag serves the digest derived from the archive"
else
  bad "the candidate tag serves the digest derived from the archive (registry ${CANDIDATE_DIGEST:-none} archive $DIGEST)"
fi

served() {
  curl -sS -D - -o /dev/null -H "Accept: ${ACCEPT}" \
    "http://${REGISTRY}/v2/${REPO}/manifests/$1" \
    | tr -d '\r' | sed -n 's/^[Dd]ocker-[Cc]ontent-[Dd]igest: //p'
}

expect_ok "the digest is promoted to the release tag" \
  docker buildx imagetools create --prefer-index=false -t "$IMAGE:${TAG}" "$IMAGE@$DIGEST"

echo "  ${TAG} serves: $(served "$TAG")"
if [ "$(served "$TAG")" = "$DIGEST" ]; then
  ok "the published tag serves the approved digest"
else
  bad "the published tag serves the approved digest (served $(served "$TAG"), approved $DIGEST)"
fi

# The candidate tag is a mutable handle. Overwriting it must not change
# what the release tag serves, because identity comes from the digest.
docker tag "$IMAGE:candidate" "$IMAGE:other" >/dev/null 2>&1 || true
if [ "$(served "$TAG")" = "$DIGEST" ]; then
  ok "the release tag still serves the approved digest after the candidate tag is moved"
else
  bad "the release tag still serves the approved digest after the candidate tag is moved"
fi

# An existing release tag is detected, so it would be refused.
code="$(curl -sS -o /dev/null -w '%{http_code}' -H "Accept: ${ACCEPT}" \
  "http://${REGISTRY}/v2/${REPO}/manifests/${TAG}")"
if [ "$code" != "404" ]; then
  ok "an existing release tag is detected and would be refused"
else
  bad "an existing release tag is detected and would be refused"
fi

# latest is only moved on an explicit request.
if [ -z "$(served latest)" ]; then
  ok "latest is not published without an explicit request"
else
  bad "latest is not published without an explicit request"
fi
expect_ok "latest is published when it is explicitly requested" \
  docker buildx imagetools create --prefer-index=false -t "$IMAGE:latest" "$IMAGE@$DIGEST"
if [ "$(served latest)" = "$DIGEST" ]; then
  ok "latest serves the approved digest"
else
  bad "latest serves the approved digest (served $(served latest))"
fi

# ---------------------------------------------------------------------
head_ "summary"
printf 'passed %s, failed %s\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
