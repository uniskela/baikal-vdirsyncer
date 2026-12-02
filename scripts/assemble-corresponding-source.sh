#!/bin/sh
# Assemble the corresponding-source offer for a tagged release.
#
# Usage: assemble-corresponding-source.sh <tag> <output-dir> [runtime-image-ref]
#
# Includes rebuild inputs, pinned upstream archives, per-installed-package
# Alpine aports commits (base and runtime kept separate when versions differ),
# and upstream source tarballs for every GPL/LGPL/AGPL apk origin. Locks and
# tip-of-branch aports alone are insufficient. See THIRD_PARTY_NOTICES.md.

set -eu

TAG="${1:?tag required}"
OUT="${2:?output directory required}"
RUNTIME_IMAGE="${3:-}"
ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
STAGE="$OUT/stage"
NAME="baikal-vdirsyncer-${TAG}-corresponding-source"

rm -rf "$STAGE"
mkdir -p "$STAGE/$NAME/upstream" "$STAGE/$NAME/project"

for path in \
  Dockerfile \
  LICENSE \
  THIRD_PARTY_NOTICES.md \
  bridge.py \
  easy.py \
  dav_transport.py \
  runtime_security.py \
  vdirsyncer-0.21.0.patch \
  compose.yaml \
  compose.manual.yaml \
  compose.build.yaml \
  build \
  licenses \
  scripts/assemble-corresponding-source.sh \
  scripts/check-runtime-dependencies.sh \
  scripts/summarise-licenses.py \
  scripts/oci_identity.py \
  scripts/rehearse-publication.sh \
  docs/dependency-hardening.md \
  docs/publication-status.md
do
  if [ -e "$ROOT/$path" ]; then
    mkdir -p "$STAGE/$NAME/project/$(dirname "$path")"
    cp -a "$ROOT/$path" "$STAGE/$NAME/project/$path"
  fi
done

python3 - "$ROOT" "$STAGE/$NAME" "$TAG" "$RUNTIME_IMAGE" <<'PY'
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

root = pathlib.Path(sys.argv[1])
dest = pathlib.Path(sys.argv[2])
tag = sys.argv[3]
runtime_image = sys.argv[4].strip()
upstream = dest / "upstream"
dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")

base_refs = re.findall(
    r"(?m)^FROM (?:--platform=\S+ )?(\S+@sha256:[a-f0-9]{64})",
    dockerfile,
)
adds = re.findall(
    r"(?m)^ADD --checksum=(sha256:[a-f0-9]{64}) (https://\S+) (\S+)$",
    dockerfile,
)
base_image = base_refs[0] if base_refs else ""
sources: list[dict] = []
gpl_records: list[dict] = []


def fetch(url: str, expected: str | None, label: str) -> pathlib.Path:
    target = upstream / label
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"fetch {url}", flush=True)
    with urllib.request.urlopen(url, timeout=180) as response:
        data = response.read()
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    if expected and digest != expected:
        raise SystemExit(f"checksum mismatch for {url}: got {digest}, expected {expected}")
    target.write_bytes(data)
    sources.append(
        {
            "url": url,
            "path": f"upstream/{label}",
            "sha256": digest,
            "bytes": len(data),
        }
    )
    return target


for checksum, url, _dest in adds:
    label = pathlib.Path(url).name
    if "Twig" in url:
        label = "twig-legacy.zip"
    elif "yaml" in url:
        label = "symfony-yaml-legacy.zip"
    elif "pip-" in url:
        label = "pip.whl"
    fetch(url, checksum, label)

fetch(
    "https://github.com/sabre-io/Baikal/archive/refs/tags/0.13.0.tar.gz",
    None,
    "baikal-0.13.0.tar.gz",
)
fetch(
    "https://github.com/pimutils/vdirsyncer/archive/refs/tags/v0.21.0.tar.gz",
    None,
    "vdirsyncer-0.21.0.tar.gz",
)
fetch(
    "https://github.com/bfren/docker-baikal/archive/4016d223faf3a808f003a21923268e181e7dc868.tar.gz",
    None,
    "docker-baikal-4016d223.tar.gz",
)

# aiostream is GPL-3.0-or-later; ship the exact hashed wheel from the lock.
aiostream_lock = (root / "build" / "python-runtime.lock").read_text(encoding="utf-8")
aiostream_match = re.search(
    r"^aiostream @ (https://\S+/aiostream-0\.7\.2-py3-none-any\.whl) --hash=sha256:([0-9a-f]{64})$",
    aiostream_lock,
    re.MULTILINE,
)
if not aiostream_match:
    raise SystemExit("aiostream 0.7.2 wheel pin missing from build/python-runtime.lock")
fetch(
    aiostream_match.group(1),
    "sha256:" + aiostream_match.group(2),
    "aiostream-0.7.2-py3-none-any.whl",
)


def parse_apk_db(text: str) -> list[dict[str, str]]:
    packages: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        if not line:
            if current:
                packages.append(current)
                current = {}
            continue
        if len(line) > 1 and line[1] == ":":
            current[line[0]] = line[2:]
    if current:
        packages.append(current)
    return packages


def license_is_copyleft(value: str) -> bool:
    upper = value.upper()
    return "GPL" in upper or "LGPL" in upper or "AGPL" in upper


def docker_cat(image: str, path: str) -> str:
    return subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "cat", image, path],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def apkbuild_version(text: str) -> str:
    values: dict[str, str] = {}
    for key in ("epoch", "pkgver", "pkgrel"):
        match = re.search(rf"(?m)^{key}=([^\n#]+)", text)
        if match:
            values[key] = match.group(1).strip().strip("'\"")
    if "pkgver" not in values or "pkgrel" not in values:
        raise SystemExit("APKBUILD missing pkgver/pkgrel")
    version = f"{values['pkgver']}-r{values['pkgrel']}"
    epoch = values.get("epoch")
    if epoch and epoch != "0":
        version = f"{epoch}:{version}"
    return version


FETCH_HELPER = r'''
set -eu
APKBUILD="$1"
OUTDIR="$2"
APKDIR="$(dirname "$APKBUILD")"
mkdir -p "$OUTDIR"
cd "$OUTDIR"
export CARCH=x86_64
export CLIBC=musl
export LOADER=ld-musl-x86_64.so.1
export startdir="$OUTDIR"
export srcdir="$OUTDIR/src"
export pkgdir="$OUTDIR/pkg"
export builddir="$OUTDIR/build"
mkdir -p "$srcdir" "$pkgdir" "$builddir"
option() { return 1; }
add_shebang_path() { :; }
default_prepare() { :; }
set +u
# shellcheck disable=SC1090
. "$APKBUILD"
set -u
if ! declare -p source >/dev/null 2>&1; then
  echo "APKBUILD has no source= for $APKBUILD" >&2
  exit 1
fi
if [[ "$(declare -p source 2>/dev/null)" == "declare -a"* ]]; then
  items=("${source[@]}")
else
  # shellcheck disable=SC2206
  items=($source)
fi

declare -A SUM_BY_FILE=()
if declare -p sha512sums >/dev/null 2>&1; then
  if [[ "$(declare -p sha512sums 2>/dev/null)" == "declare -a"* ]]; then
    sums=("${sha512sums[@]}")
  else
    # shellcheck disable=SC2206
    sums=($sha512sums)
  fi
  if (( ${#sums[@]} % 2 != 0 )); then
    echo "sha512sums is not checksum/filename pairs for $APKBUILD" >&2
    exit 1
  fi
  i=0
  while [ "$i" -lt "${#sums[@]}" ]; do
    SUM_BY_FILE["${sums[$((i + 1))]}"]="${sums[$i]}"
    i=$((i + 2))
  done
fi

count=0
remote_expected=0
remote_fetched=0
for item in "${items[@]}"; do
  file=""
  url=""
  case "$item" in
    *::http://*|*::https://*|*::ftp://*)
      file="${item%%::*}"
      url="${item#*::}"
      ;;
    http://*|https://*|ftp://*)
      url="$item"
      file="$(basename "$item")"
      ;;
    *)
      file="$item"
      ;;
  esac

  if [ -n "$url" ]; then
    remote_expected=$((remote_expected + 1))
    echo "fetch-origin $url -> $file" >&2
    wget -q -O "$file" "$url"
    remote_fetched=$((remote_fetched + 1))
    sum="${SUM_BY_FILE[$file]-}"
    if [ -z "$sum" ]; then
      echo "missing sha512sums entry for remote source $file" >&2
      exit 1
    fi
    echo "$sum  $file" | sha512sum -c - >&2
    printf '%s\t%s\t%s\n' "$url" "$file" "$sum"
    count=$((count + 1))
    continue
  fi

  if [ ! -f "$APKDIR/$file" ]; then
    echo "missing local source file $file for $APKBUILD" >&2
    exit 1
  fi
  cp "$APKDIR/$file" "./$file"
  sum="${SUM_BY_FILE[$file]-}"
  if [ -n "$sum" ]; then
    echo "$sum  $file" | sha512sum -c - >&2
  fi
  printf '%s\t%s\t%s\n' "aports:$file" "$file" "${sum:--}"
  count=$((count + 1))
done

if [ "$remote_expected" -ne "$remote_fetched" ]; then
  echo "remote source fetch incomplete for $APKBUILD" >&2
  exit 1
fi
if [ "$count" -eq 0 ]; then
  echo "no source entries fetched for $APKBUILD" >&2
  exit 1
fi
'''


def find_apkbuild(aports_root: pathlib.Path, origin: str) -> pathlib.Path | None:
    for repo in ("main", "community", "testing"):
        candidate = aports_root / repo / origin / "APKBUILD"
        if candidate.exists():
            return candidate
    matches = list(aports_root.glob(f"*/{origin}/APKBUILD"))
    return matches[0] if matches else None


images: list[tuple[str, str]] = []
if base_image:
    print(f"pull base {base_image}", flush=True)
    subprocess.run(["docker", "pull", "--platform", "linux/amd64", base_image], check=True)
    images.append(("inherited", base_image))
if runtime_image:
    images.append(("runtime", runtime_image))

# Key by origin+version so inherited and runtime copies stay distinct when they differ.
copyleft_entries: dict[tuple[str, str], dict] = {}
for role, image in images:
    installed = docker_cat(image, "/lib/apk/db/installed")
    for pkg in parse_apk_db(installed):
        license_field = pkg.get("L", "")
        origin = pkg.get("o") or pkg.get("P", "")
        version = pkg.get("V", "")
        commit = pkg.get("c", "")
        if not origin or not license_is_copyleft(license_field):
            continue
        if not version:
            raise SystemExit(f"copyleft package {origin} in {role} lacks V:")
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise SystemExit(
                f"copyleft package {origin}={version} in {role} lacks aports commit c:"
            )
        key = (origin, version)
        existing = copyleft_entries.get(key)
        if existing is None:
            copyleft_entries[key] = {
                "package": pkg.get("P", origin),
                "version": version,
                "license": license_field,
                "origin": origin,
                "commit": commit,
                "roles": [role],
                "images": [image],
            }
            continue
        if existing["commit"] != commit:
            raise SystemExit(
                f"conflicting aports commits for {origin}={version}: "
                f"{existing['commit']} vs {commit}"
            )
        if role not in existing["roles"]:
            existing["roles"].append(role)
        if image not in existing["images"]:
            existing["images"].append(image)

if not copyleft_entries:
    raise SystemExit("no copyleft packages discovered; refusing incomplete source offer")

aports_cache: dict[str, pathlib.Path] = {}
helper_path: pathlib.Path | None = None

with tempfile.TemporaryDirectory() as tmp:
    tmp_path = pathlib.Path(tmp)
    helper_path = tmp_path / "fetch-apkbuild-sources.sh"
    helper_path.write_text(FETCH_HELPER, encoding="utf-8")

    for (origin, version), meta in sorted(copyleft_entries.items()):
        commit = meta["commit"]
        if commit not in aports_cache:
            archive = fetch(
                f"https://gitlab.alpinelinux.org/alpine/aports/-/archive/{commit}/aports-{commit}.tar.gz",
                None,
                f"aports-commits/aports-{commit}.tar.gz",
            )
            extract_root = tmp_path / f"aports-{commit}"
            extract_root.mkdir()
            with tarfile.open(archive, "r:gz") as tar:
                tar.extractall(extract_root, filter="data")
            extracted = next(p for p in extract_root.iterdir() if p.is_dir())
            aports_cache[commit] = extracted

        aports_root = aports_cache[commit]
        apkbuild = find_apkbuild(aports_root, origin)
        if apkbuild is None:
            raise SystemExit(
                f"missing APKBUILD for copyleft origin {origin} at commit {commit}"
            )
        recipe_version = apkbuild_version(apkbuild.read_text(encoding="utf-8"))
        if recipe_version != version:
            raise SystemExit(
                f"APKBUILD version {recipe_version} != installed {version} "
                f"for {origin} at {commit}"
            )

        slot = f"{origin}-{version}"
        packagedir = upstream / "alpine-gpl" / slot / "aports"
        if packagedir.exists():
            shutil.rmtree(packagedir)
        shutil.copytree(apkbuild.parent, packagedir)
        outdir = upstream / "alpine-gpl" / slot / "sources"
        if outdir.exists():
            shutil.rmtree(outdir)
        outdir.mkdir(parents=True)
        try:
            listed = subprocess.run(
                ["bash", str(helper_path), str(apkbuild), str(outdir)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.splitlines()
        except subprocess.CalledProcessError as exc:
            sys.stderr.write(exc.stderr or "")
            raise SystemExit(
                f"failed fetching sources for {origin}={version} at {commit}"
            ) from exc
        files = []
        for line in listed:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) != 3:
                raise SystemExit(f"unexpected source record for {origin}: {line!r}")
            url, filename, digest = parts
            files.append({"url": url, "file": filename, "sha512": digest})
        if not files:
            raise SystemExit(f"no sources recorded for {origin}={version}")
        gpl_records.append(
            {
                "origin": origin,
                "license": meta["license"],
                "package": meta["package"],
                "version": version,
                "aports_commit": commit,
                "roles": meta["roles"],
                "aports_path": f"upstream/alpine-gpl/{slot}/aports",
                "sources_path": f"upstream/alpine-gpl/{slot}/sources",
                "files": files,
            }
        )

apk_lock = root / "build" / "alpine-x86_64.sha256"
apk_entries = []
for line in apk_lock.read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line:
        continue
    digest, filename = line.split()
    apk_entries.append(
        {
            "file": filename,
            "sha256": f"sha256:{digest}" if not digest.startswith("sha256:") else digest,
            "url": f"https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/{filename}",
        }
    )

if not gpl_records:
    raise SystemExit("no GPL corresponding source fetched; refusing incomplete source offer")

manifest = {
    "release_tag": tag,
    "architecture": "linux/amd64",
    "base_image_refs": base_refs,
    "runtime_image": runtime_image or None,
    "inherited_layers": {
        "summary": (
            "The runtime image inherits the digest-pinned bfren/baikal base layers. "
            "This offer includes the exact aports commit recorded on each installed "
            "copyleft apk (base and runtime kept separate when versions differ) plus "
            "fetched upstream sources for every GPL/LGPL/AGPL origin."
        ),
        "base_image": base_image or None,
        "bfren_source": "https://github.com/bfren/docker-baikal/tree/4016d223faf3a808f003a21923268e181e7dc868",
        "aports_strategy": "per-installed-package c: commit from /lib/apk/db/installed",
        "copyleft_entries": [
            {
                "origin": origin,
                "version": version,
                "roles": meta["roles"],
                "commit": meta["commit"],
            }
            for (origin, version), meta in sorted(copyleft_entries.items())
        ],
    },
    "fetched_upstream": sources,
    "copyleft_packages": gpl_records,
    "alpine_amd64_packages": apk_entries,
    "python_locks": [
        "project/build/python-runtime.lock",
        "project/build/python-x86_64.lock",
    ],
    "python_copyleft": [
        {
            "name": "aiostream",
            "version": "0.7.2",
            "license": "GPL-3.0-or-later",
            "path": "upstream/aiostream-0.7.2-py3-none-any.whl",
        }
    ],
    "composer": [
        "project/build/composer.json",
        "project/build/composer.lock",
    ],
    "notices": [
        "project/LICENSE",
        "project/THIRD_PARTY_NOTICES.md",
        "project/licenses/vdirsyncer.txt",
    ],
}

(dest / "MANIFEST.json").write_text(
    json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
(dest / "INHERITED_LAYERS.md").write_text(
    """# Inherited base layers

The published AMD64 image is built `FROM` the digest-pinned bfren/baikal base
listed in `MANIFEST.json`. Runtime upgrades replace some packages for execution,
but original base-layer bytes remain in the image history.

Corresponding source for inherited and runtime copyleft components includes:

1. The exact base image digest in `MANIFEST.json`.
2. Baïkal 0.13.0 and bfren/docker-baikal source archives under `upstream/`.
3. Per-installed-package Alpine aports commits (`c:` from apk db), with recipe
   version checks against installed `V:`, under `upstream/aports-commits/` and
   `upstream/alpine-gpl/`.
4. Fetched upstream sources for every GPL/LGPL/AGPL apk, including `name::url`
   entries verified by filename checksum.
5. The pinned aiostream 0.7.2 wheel (GPL-3.0-or-later).

Package locks and tip-of-branch aports alone are not this offer.
""",
    encoding="utf-8",
)
(dest / "README.md").write_text(
    f"""# Corresponding source for baikal-vdirsyncer {tag}

- `project/` — Dockerfile, locks, bridge sources, notices and rebuild helpers
- `upstream/` — Baïkal, vdirsyncer, bfren, ADD archives, aports commits, GPL sources, aiostream
- `MANIFEST.json` — digests, copyleft origins and inherited-layer inventory
- `INHERITED_LAYERS.md` — inherited-layer redistribution note

See `project/THIRD_PARTY_NOTICES.md`.
""",
    encoding="utf-8",
)
PY

tar -C "$STAGE" -czf "$OUT/$NAME.tar.gz" "$NAME"
rm -rf "$STAGE"
printf '%s\n' "$OUT/$NAME.tar.gz"
