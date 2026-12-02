#!/bin/sh
# Rehearse the gated publication path against an isolated disposable registry.
# Does not touch GHCR or create GitHub releases.
#
# Usage: sh scripts/rehearse-publication.sh
#
# Exercises:
#   1. Config-digest identity (survives compression)
#   2. Docker CLI push of sha-<rev> (no skopeo docker-daemon transport)
#   3. Registry digest-preserving promotion for version + latest
#   4. Idempotent re-promotion (retry after partial success)
#   5. Optional corresponding-source assembly against the rehearsed image

set -eu

ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

REGISTRY_NAME="${REHEARSE_REGISTRY_NAME:-baikal-vdirsyncer-rehearse-registry}"
REGISTRY_PORT="${REHEARSE_REGISTRY_PORT:-5111}"
SKOPEO_IMAGE="${REHEARSE_SKOPEO_IMAGE:-quay.io/skopeo/stable:v1.18.0}"
REPO="127.0.0.1:${REGISTRY_PORT}/baikal-vdirsyncer-rehearse"
REV="$(git rev-parse HEAD | cut -c1-12)"
SHA_TAG="sha-${REV}"
VERSION_TAG="v0.0.0-rehearse"
WORKDIR="${TMPDIR:-/tmp}/baikal-vdirsyncer-rehearse-$$"
SOURCE_BUNDLE="${REHEARSE_SOURCE_BUNDLE:-1}"
# Optional prebuilt local image (avoids a second full build when disk is tight).
EXISTING_IMAGE="${REHEARSE_IMAGE:-}"

cleanup() {
  docker rm -f "$REGISTRY_NAME" >/dev/null 2>&1 || true
  docker rmi "${REPO}:${SHA_TAG}" >/dev/null 2>&1 || true
  rm -rf "$WORKDIR"
}
trap cleanup EXIT

mkdir -p "$WORKDIR"
echo "Starting disposable registry on 127.0.0.1:${REGISTRY_PORT}"
docker rm -f "$REGISTRY_NAME" >/dev/null 2>&1 || true
docker run -d --rm --name "$REGISTRY_NAME" \
  -p "127.0.0.1:${REGISTRY_PORT}:5000" \
  registry:2 >/dev/null

# Wait for registry readiness.
i=0
while [ "$i" -lt 30 ]; do
  if wget -q -O /dev/null "http://127.0.0.1:${REGISTRY_PORT}/v2/" 2>/dev/null \
    || curl -fsS "http://127.0.0.1:${REGISTRY_PORT}/v2/" >/dev/null 2>&1; then
    break
  fi
  i=$((i + 1))
  sleep 1
done

skopeo() {
  docker run --rm --network host "$SKOPEO_IMAGE" "$@"
}

if [ -n "$EXISTING_IMAGE" ]; then
  echo "Reusing local image $EXISTING_IMAGE"
  docker image inspect "$EXISTING_IMAGE" >/dev/null
  docker tag "$EXISTING_IMAGE" "${REPO}:${SHA_TAG}"
else
  echo "Building rehearsed AMD64 image"
  docker buildx build --load --platform linux/amd64 \
    --tag "${REPO}:${SHA_TAG}" \
    --label "org.opencontainers.image.revision=${REV}" \
    .
fi

# Config digest from docker save (stable when local image ID is an OCI index).
docker save --platform linux/amd64 "${REPO}:${SHA_TAG}" -o "$WORKDIR/image.tar"
tar -xOf "$WORKDIR/image.tar" manifest.json > "$WORKDIR/manifest.json"
CONFIG="$(
  jq -er '.[0].Config | split("/")[-1] | rtrimstr(".json") | "sha256:" + .' \
    "$WORKDIR/manifest.json"
)"
rm -f "$WORKDIR/image.tar"
printf '%s\n' "$CONFIG" | grep -Eq '^sha256:[0-9a-f]{64}$'
echo "Tested config digest: $CONFIG"
echo "Local image ID: $(docker image inspect "${REPO}:${SHA_TAG}" --format '{{.Id}}')"

echo "Pushing ${REPO}:${SHA_TAG} via Docker CLI"
docker push "${REPO}:${SHA_TAG}"

remote_config_from_ref() {
  ref="$1"
  raw="$(skopeo inspect --tls-verify=false --raw "$ref")"
  media="$(printf '%s' "$raw" | jq -er '.mediaType // empty')"
  case "$media" in
    *image.index*|*manifest.list*)
      child="$(printf '%s' "$raw" | jq -er '
        .manifests[]
        | select(
            .platform.os == "linux"
            and .platform.architecture == "amd64"
            and ((.annotations["vnd.docker.reference.type"] // "") != "attestation-manifest")
          )
        | .digest')"
      skopeo inspect --tls-verify=false --raw "docker://${REPO}@${child}" \
        | jq -er '.config.digest'
      ;;
    *)
      printf '%s' "$raw" | jq -er '.config.digest'
      ;;
  esac
}

REMOTE_CONFIG="$(remote_config_from_ref "docker://${REPO}:${SHA_TAG}")"
if [ "$REMOTE_CONFIG" != "$CONFIG" ]; then
  echo "remote config $REMOTE_CONFIG != tested $CONFIG" >&2
  exit 1
fi

resolve_amd64_manifest() {
  ref="$1"
  raw="$(skopeo inspect --tls-verify=false --raw "$ref")"
  media="$(printf '%s' "$raw" | jq -er '.mediaType // empty')"
  case "$media" in
    *image.index*|*manifest.list*)
      printf '%s' "$raw" | jq -er '
        .manifests[]
        | select(
            .platform.os == "linux"
            and .platform.architecture == "amd64"
            and ((.annotations["vnd.docker.reference.type"] // "") != "attestation-manifest")
          )
        | .digest'
      ;;
    *)
      skopeo inspect --tls-verify=false --format '{{.Digest}}' "$ref"
      ;;
  esac
}

DIGEST="$(resolve_amd64_manifest "docker://${REPO}:${SHA_TAG}")"
printf '%s\n' "$DIGEST" | grep -Eq '^sha256:[0-9a-f]{64}$'
echo "Registry amd64 manifest digest: $DIGEST"

promote() {
  tag="$1"
  skopeo copy --src-tls-verify=false --dest-tls-verify=false \
    "docker://${REPO}@${DIGEST}" "docker://${REPO}:${tag}"
  remote="$(resolve_amd64_manifest "docker://${REPO}:${tag}")"
  if [ "$remote" != "$DIGEST" ]; then
    echo "digest mismatch for ${tag}: $remote != $DIGEST" >&2
    exit 1
  fi
  tag_config="$(remote_config_from_ref "docker://${REPO}:${tag}")"
  if [ "$tag_config" != "$CONFIG" ]; then
    echo "config mismatch for ${tag}: $tag_config != $CONFIG" >&2
    exit 1
  fi
}

echo "Digest-preserving promotion of ${VERSION_TAG} and latest"
promote "$VERSION_TAG"
promote latest

echo "Idempotent re-promotion (failed-publication retry)"
promote "$VERSION_TAG"
promote latest

if [ "$SOURCE_BUNDLE" = "1" ]; then
  echo "Assembling corresponding source against rehearsed image"
  mkdir -p "$WORKDIR/source"
  sh scripts/assemble-corresponding-source.sh \
    "$VERSION_TAG" \
    "$WORKDIR/source" \
    "${REPO}:${SHA_TAG}"
  bundle="$(echo "$WORKDIR/source"/*-corresponding-source.tar.gz)"
  test -f "$bundle"
  tar -tzf "$bundle" | grep -F 'aiostream-0.7.2-py3-none-any.whl' >/dev/null
  tar -xOf "$bundle" "*/MANIFEST.json" 2>/dev/null | head -c 1 >/dev/null || true
  python3 - "$bundle" <<'PY'
import json, sys, tarfile
bundle = sys.argv[1]
with tarfile.open(bundle, "r:gz") as tar:
    member = next(m for m in tar.getmembers() if m.name.endswith("/MANIFEST.json"))
    manifest = json.load(tar.extractfile(member))
assert manifest.get("python_copyleft"), "aiostream missing from manifest"
assert manifest.get("copyleft_packages"), "apk copyleft packages missing"
for entry in manifest["copyleft_packages"]:
    assert entry.get("aports_commit"), entry
    assert entry.get("version"), entry
    assert entry.get("files"), entry
print(f"source bundle ok: {len(manifest['copyleft_packages'])} copyleft apk entries")
PY
fi

echo "REHEARSAL OK"
echo "config_digest=$CONFIG"
echo "manifest_digest=$DIGEST"
echo "tags=${SHA_TAG},${VERSION_TAG},latest"
echo "registry=127.0.0.1:${REGISTRY_PORT} (disposed on exit)"
