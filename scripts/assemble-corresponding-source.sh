#!/bin/sh
# Assemble the corresponding-source offer for a tagged release.
#
# Usage: assemble-corresponding-source.sh <tag> <output-dir>
#
# The archive contains everything needed to rebuild the AMD64 image from this
# tag, plus pinned upstream source archives referenced by the Dockerfile and
# a disclosure of inherited base layers. See THIRD_PARTY_NOTICES.md.

set -eu

TAG="${1:?tag required}"
OUT="${2:?output directory required}"
ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
STAGE="$OUT/stage"
NAME="baikal-vdirsyncer-${TAG}-corresponding-source"

rm -rf "$STAGE"
mkdir -p "$STAGE/$NAME/upstream" "$STAGE/$NAME/project"

# Project sources required to rebuild (complete corresponding source for the
# bridge build scripts and GPL-relevant packaging).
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

python3 - "$ROOT" "$STAGE/$NAME" "$TAG" <<'PY'
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import sys
import urllib.request

root = pathlib.Path(sys.argv[1])
dest = pathlib.Path(sys.argv[2])
tag = sys.argv[3]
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

sources = []


def fetch(url: str, expected: str | None, label: str) -> dict:
    target = upstream / label
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"fetch {url}", flush=True)
    with urllib.request.urlopen(url, timeout=120) as response:
        data = response.read()
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    if expected and digest != expected:
        raise SystemExit(f"checksum mismatch for {url}: got {digest}, expected {expected}")
    target.write_bytes(data)
    entry = {
        "url": url,
        "path": f"upstream/{label}",
        "sha256": digest,
        "bytes": len(data),
    }
    sources.append(entry)
    return entry


for checksum, url, _dest in adds:
    label = pathlib.Path(url).name
    if "Twig" in url:
        label = "twig-legacy.zip"
    elif "yaml" in url:
        label = "symfony-yaml-legacy.zip"
    elif "pip-" in url:
        label = "pip.whl"
    fetch(url, checksum, label)

# Baïkal 0.13.0 release source (GPL-3.0-only).
fetch(
    "https://github.com/sabre-io/Baikal/archive/refs/tags/0.13.0.tar.gz",
    None,
    "baikal-0.13.0.tar.gz",
)
# vdirsyncer 0.21.0 source (BSD-3-Clause).
fetch(
    "https://github.com/pimutils/vdirsyncer/archive/refs/tags/v0.21.0.tar.gz",
    None,
    "vdirsyncer-0.21.0.tar.gz",
)
# bfren docker-baikal tree referenced by Stage 2B documentation.
fetch(
    "https://github.com/bfren/docker-baikal/archive/4016d223faf3a808f003a21923268e181e7dc868.tar.gz",
    None,
    "docker-baikal-4016d223.tar.gz",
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

manifest = {
    "release_tag": tag,
    "architecture": "linux/amd64",
    "base_image_refs": base_refs,
    "inherited_layers": {
        "summary": (
            "The runtime image inherits the digest-pinned bfren/baikal base layers. "
            "Later build stages install upgraded nginx, libxml2, Twig and Symfony YAML "
            "copies used at runtime. Superseded package bytes remain recoverable in "
            "lower layers and are included in this corresponding-source inventory via "
            "the base image digest, the bfren build tree, Baïkal 0.13.0, and the AMD64 "
            "Alpine package lock."
        ),
        "base_image": base_refs[0] if base_refs else None,
        "bfren_source": "https://github.com/bfren/docker-baikal/tree/4016d223faf3a808f003a21923268e181e7dc868",
        "runtime_apk_lock": "project/build/alpine-x86_64.sha256",
    },
    "fetched_upstream": sources,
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
listed in `MANIFEST.json`. Runtime packages that Stage 2B upgrades (nginx,
libxml2, Twig, Symfony YAML) replace the copies used when the container runs,
but the original base-layer bytes remain part of the image history.

Corresponding source for those inherited layers is provided by:

1. The exact base image digest in `MANIFEST.json`.
2. The bfren/docker-baikal source archive under `upstream/`.
3. The Baïkal 0.13.0 source archive under `upstream/` (GPL-3.0-only).
4. The Alpine v3.24 AMD64 package lock under `project/build/alpine-x86_64.sha256`,
   which names every APK the bridge build installs over the base.

Rebuild with the `Dockerfile` and locks in `project/`. Upstream homepage links
alone are not the offer; the pinned digests and archives in this bundle are.
""",
    encoding="utf-8",
)

(dest / "README.md").write_text(
    f"""# Corresponding source for baikal-vdirsyncer {tag}

This archive is the source offer that accompanies a published container image.

- `project/` — Dockerfile, locks, bridge sources, notices and rebuild helpers
- `upstream/` — pinned Baïkal, vdirsyncer, bfren and Dockerfile ADD archives
- `MANIFEST.json` — digests, URLs and inherited-layer inventory
- `INHERITED_LAYERS.md` — security/redistribution note for base layers

See `project/THIRD_PARTY_NOTICES.md`.
""",
    encoding="utf-8",
)
PY

tar -C "$STAGE" -czf "$OUT/$NAME.tar.gz" "$NAME"
rm -rf "$STAGE"
printf '%s\n' "$OUT/$NAME.tar.gz"
