#!/bin/sh
# Create and push an annotated semver tag on main to trigger Release Image.
# Does not change workflows, the publication gate file, or GHCR visibility.
#
# Usage:
#   sh scripts/release.sh [--dry-run] <patch|minor|major|X.Y.Z|vX.Y.Z>
#
# Prerequisites: clean tracked tree on main, synced with origin/main,
# .github/publish-enabled is exactly true, and the proposed tag is new and
# greater than the latest remote vMAJOR.MINOR.PATCH tag.

set -eu

ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

DRY_RUN=0
BUMP=

usage() {
  echo "Usage: sh scripts/release.sh [--dry-run] <patch|minor|major|X.Y.Z|vX.Y.Z>" >&2
  exit 2
}

die() {
  echo "error: $*" >&2
  exit 1
}

# Canonical SemVer core only: no leading zeros (0 is allowed; 01 is not).
is_semver() {
  printf '%s' "$1" | grep -Eq '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
}

normalize_version() {
  ver="$1"
  case "$ver" in
    v*) ver="${ver#v}" ;;
  esac
  is_semver "$ver" || die "invalid semantic version '$1' (want X.Y.Z)"
  printf '%s' "$ver"
}

# Return 0 when left > right (both X.Y.Z).
version_gt() {
  left="$1"
  right="$2"
  [ "$left" != "$right" ] || return 1
  highest="$(printf '%s\n%s\n' "$left" "$right" | sort -V | tail -n 1)"
  [ "$highest" = "$left" ]
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      ;;
    -*)
      die "unknown option: $1"
      ;;
    *)
      [ -z "$BUMP" ] || usage
      BUMP="$1"
      shift
      ;;
  esac
done

[ -n "$BUMP" ] || usage

command -v git >/dev/null 2>&1 || die "git is required"
command -v sort >/dev/null 2>&1 || die "sort is required"

[ "$(git rev-parse --is-inside-work-tree 2>/dev/null)" = "true" ] || die "not a git repository"

branch="$(git branch --show-current 2>/dev/null || true)"
[ "$branch" = "main" ] || die "must be on main (currently '${branch:-detached}')"

# Refuse dirty tracked files so HEAD is exactly what will be tagged.
git update-index --refresh >/dev/null 2>&1 || true
git diff-index --quiet HEAD -- || die "working tree has uncommitted changes to tracked files"

echo "Fetching origin/main and tags..."
git fetch --tags origin
git fetch origin main

local_sha="$(git rev-parse HEAD)"
remote_sha="$(git rev-parse origin/main)"
[ "$local_sha" = "$remote_sha" ] || die "main is not synchronized with origin/main (local $local_sha, origin/main $remote_sha)"

gate="$(tr -d '[:space:]' < .github/publish-enabled)"
[ "$gate" = "true" ] || die ".github/publish-enabled must be exactly true (found '$gate')"

# Prefer remote tags so stale/unpublished local tags cannot inflate the baseline.
latest="$(
  git ls-remote --tags origin 'refs/tags/v*.*.*' |
    awk '{print $2}' |
    sed -e 's#^refs/tags/##' -e 's/\^{}$//' |
    grep -E '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$' |
    sed 's/^v//' |
    sort -u -V |
    tail -n 1 || true
)"
if [ -z "$latest" ]; then
  latest="0.0.0"
  echo "No remote semver tags found; treating baseline as 0.0.0"
else
  echo "Latest remote semantic version: v${latest}"
fi

case "$BUMP" in
  patch|minor|major)
    major="${latest%%.*}"
    rest="${latest#*.}"
    minor="${rest%%.*}"
    patch="${rest#*.}"
    case "$BUMP" in
      patch) patch=$((patch + 1)) ;;
      minor)
        minor=$((minor + 1))
        patch=0
        ;;
      major)
        major=$((major + 1))
        minor=0
        patch=0
        ;;
    esac
    next="${major}.${minor}.${patch}"
    ;;
  *)
    next="$(normalize_version "$BUMP")"
    ;;
esac

tag="v${next}"

if git rev-parse -q --verify "refs/tags/${tag}" >/dev/null; then
  die "tag ${tag} already exists locally"
fi
if git ls-remote --tags origin "refs/tags/${tag}" | grep -q .; then
  die "tag ${tag} already exists on origin"
fi

version_gt "$next" "$latest" || die "refusing ${tag}: must be greater than latest v${latest}"

short_sha="$(git rev-parse --short=12 "$local_sha")"
subject="$(git log -1 --format='%s' "$local_sha")"

echo
echo "Proposed release"
echo "  tag:    ${tag}"
echo "  commit: ${local_sha} (${short_sha})"
echo "  subject:${subject}"
echo "  gate:   publish-enabled=${gate}"
echo

if [ "$DRY_RUN" -eq 1 ]; then
  echo "dry-run: would create annotated tag ${tag} on ${local_sha} and push to origin"
  echo "dry-run: release workflow would wait for the release environment approval"
  exit 0
fi

if [ ! -t 0 ] && [ ! -r /dev/tty ]; then
  die "confirmation required but no TTY available (re-run interactively or use --dry-run)"
fi

printf "Create and push %s to origin? [y/N] " "$tag" >/dev/tty
read -r answer </dev/tty
case "$answer" in
  y|Y|yes|YES) ;;
  *)
    echo "Aborted"
    exit 1
    ;;
esac

# Recheck origin/main after confirmation so a concurrent push cannot race the tag.
echo "Rechecking origin/main before tagging..."
git fetch origin main
remote_sha="$(git rev-parse origin/main)"
[ "$(git rev-parse HEAD)" = "$local_sha" ] || die "HEAD moved during confirmation (expected $local_sha)"
[ "$local_sha" = "$remote_sha" ] || die "origin/main moved during confirmation (local $local_sha, origin/main $remote_sha)"

git tag -a "$tag" -m "baikal-vdirsyncer ${tag}" "$local_sha"
git push origin "refs/tags/${tag}"

echo "Pushed ${tag}."

repo_web="$(git remote get-url origin | sed -e 's#git@github.com:#https://github.com/#' -e 's#\.git$##')"
actions_query="${repo_web}/actions?query=workflow%3A%22Release+Image%22+branch%3A${tag}"

run_url=""
if command -v gh >/dev/null 2>&1; then
  i=0
  while [ "$i" -lt 15 ]; do
    run_url="$(gh run list --workflow "Release Image" --branch "$tag" --limit 1 --json url --jq '.[0].url // empty' 2>/dev/null || true)"
    if [ -n "$run_url" ]; then
      break
    fi
    i=$((i + 1))
    sleep 2
  done
fi

echo
if [ -n "$run_url" ]; then
  echo "Approve the release environment on:"
  echo "  ${run_url}"
else
  echo "Open the Release Image run for ${tag} and approve the release environment:"
  echo "  ${actions_query}"
fi
