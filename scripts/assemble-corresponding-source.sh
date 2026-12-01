#!/bin/sh
# Assemble the corresponding-source offer for a tagged release.
#
# Usage: assemble-corresponding-source.sh <tag> <output-dir> [runtime-image-ref]
#
# Includes rebuild inputs, pinned upstream archives, Alpine aports 3.24-stable,
# and upstream source tarballs for every GPL/LGPL/AGPL apk origin installed in
# the base and (optional) runtime images. Locks/digests alone are insufficient.
# See THIRD_PARTY_NOTICES.md.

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
aports_archive = fetch(
    "https://gitlab.alpinelinux.org/alpine/aports/-/archive/3.24-stable/aports-3.24-stable.tar.gz",
    None,
    "aports-3.24-stable.tar.gz",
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


images: list[str] = []
if base_image:
    print(f"pull base {base_image}", flush=True)
    subprocess.run(["docker", "pull", "--platform", "linux/amd64", base_image], check=True)
    images.append(base_image)
if runtime_image:
    images.append(runtime_image)

copyleft_origins: dict[str, dict[str, str]] = {}
for image in images:
    installed = docker_cat(image, "/lib/apk/db/installed")
    for pkg in parse_apk_db(installed):
        license_field = pkg.get("L", "")
        origin = pkg.get("o") or pkg.get("P", "")
        if origin and license_is_copyleft(license_field):
            copyleft_origins[origin] = {
                "package": pkg.get("P", origin),
                "version": pkg.get("V", ""),
                "license": license_field,
                "origin": origin,
                "image": image,
            }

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
# APKBUILDs reference optional abuild variables; relax nounset while sourcing.
set +u
# shellcheck disable=SC1090
. "$APKBUILD"
set -u
if ! declare -p source >/dev/null 2>&1; then
  echo "APKBUILD has no source= for $APKBUILD" >&2
  exit 1
fi
# Normalise string or array forms used across aports.
if [[ "$(declare -p source 2>/dev/null)" == "declare -a"* ]]; then
  items=("${source[@]}")
else
  # shellcheck disable=SC2206
  items=($source)
fi
if declare -p sha512sums >/dev/null 2>&1; then
  if [[ "$(declare -p sha512sums 2>/dev/null)" == "declare -a"* ]]; then
    sums=("${sha512sums[@]}")
  else
    # shellcheck disable=SC2206
    sums=($sha512sums)
  fi
else
  sums=()
fi
count=0
i=0
while [ "$i" -lt "${#items[@]}" ]; do
  item="${items[$i]}"
  sum="${sums[$i]-}"
  i=$((i + 1))
  case "$item" in
    http://*|https://*|ftp://*)
      file=$(basename "$item")
      echo "fetch-origin $item" >&2
      wget -q -O "$file" "$item"
      if [ -n "$sum" ]; then
        echo "$sum  $file" | sha512sum -c - >&2
      fi
      printf '%s\t%s\t%s\n' "$item" "$file" "$sum"
      count=$((count + 1))
      ;;
    *)
      if [ -f "$APKDIR/$item" ]; then
        cp "$APKDIR/$item" "./$item"
        printf '%s\t%s\t%s\n' "aports:$item" "$item" "-"
        count=$((count + 1))
      fi
      ;;
  esac
done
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


with tempfile.TemporaryDirectory() as tmp:
    tmp_path = pathlib.Path(tmp)
    with tarfile.open(aports_archive, "r:gz") as archive:
        archive.extractall(tmp_path, filter="data")
    extracted = next(p for p in tmp_path.iterdir() if p.is_dir())
    helper = tmp_path / "fetch-apkbuild-sources.sh"
    helper.write_text(FETCH_HELPER, encoding="utf-8")

    for origin, meta in sorted(copyleft_origins.items()):
        apkbuild = find_apkbuild(extracted, origin)
        if apkbuild is None:
            raise SystemExit(f"missing APKBUILD for copyleft origin {origin}")
        # Keep the aports package directory (APKBUILD + patches) in the offer.
        packagedir = upstream / "alpine-gpl" / origin / "aports"
        if packagedir.exists():
            shutil.rmtree(packagedir)
        shutil.copytree(apkbuild.parent, packagedir)
        outdir = upstream / "alpine-gpl" / origin / "sources"
        if outdir.exists():
            shutil.rmtree(outdir)
        outdir.mkdir(parents=True)
        try:
            listed = subprocess.run(
                ["bash", str(helper), str(apkbuild), str(outdir)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.splitlines()
        except subprocess.CalledProcessError as exc:
            sys.stderr.write(exc.stderr or "")
            raise SystemExit(f"failed fetching sources for {origin}") from exc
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
            raise SystemExit(f"no sources recorded for {origin}")
        gpl_records.append(
            {
                "origin": origin,
                "license": meta["license"],
                "package": meta["package"],
                "version": meta["version"],
                "aports_path": f"upstream/alpine-gpl/{origin}/aports",
                "sources_path": f"upstream/alpine-gpl/{origin}/sources",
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

if not copyleft_origins:
    raise SystemExit("no copyleft packages discovered; refusing incomplete source offer")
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
            "This offer includes Alpine aports 3.24-stable plus upstream source "
            "tarballs for every GPL/LGPL/AGPL apk origin in the base and runtime images."
        ),
        "base_image": base_image or None,
        "bfren_source": "https://github.com/bfren/docker-baikal/tree/4016d223faf3a808f003a21923268e181e7dc868",
        "aports": "upstream/aports-3.24-stable.tar.gz",
        "copyleft_origins": sorted(copyleft_origins),
    },
    "fetched_upstream": sources,
    "copyleft_packages": gpl_records,
    "alpine_amd64_packages": apk_entries,
    "python_locks": [
        "project/build/python-runtime.lock",
        "project/build/python-x86_64.lock",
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
3. Alpine `aports-3.24-stable` under `upstream/`.
4. Per-origin APKBUILD directories and fetched upstream source tarballs under
   `upstream/alpine-gpl/` for every GPL/LGPL/AGPL apk installed in the base
   and runtime images.

Package locks and digests alone are not this offer.
""",
    encoding="utf-8",
)
(dest / "README.md").write_text(
    f"""# Corresponding source for baikal-vdirsyncer {tag}

- `project/` — Dockerfile, locks, bridge sources, notices and rebuild helpers
- `upstream/` — Baïkal, vdirsyncer, bfren, ADD archives, aports, GPL sources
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
