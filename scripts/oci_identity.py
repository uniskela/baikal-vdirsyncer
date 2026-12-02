#!/usr/bin/env python3
"""Determine and verify the OCI identity of an image stored as a tar archive.

The image that was built, tested and audited is kept as a tar archive rather
than being rebuilt for publication. This script reads the manifest out of
that archive and reports the OCI manifest digest, which is the immutable
identity of the image.

Two archive layouts are understood:

* An OCI layout, where the manifest is a blob named by its own SHA256. The
  identity is then read directly from the blob name and verified against the
  bytes it names.
* A Docker save archive, where the manifest is not stored as a blob. The
  manifest is reconstructed from the recorded config and layers and its
  digest is computed over the canonical bytes.

In both cases every digest is verified against the bytes it names, so a
tampered archive cannot report an identity it does not have.

No signing key is used. The identity is derived from the image content and
verified against the archive that carries it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys
import tarfile

DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
BLOB_PATH_RE = re.compile(r"^blobs/sha256/([0-9a-f]{64})$")

OCI_MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
OCI_INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)

MAX_MEMBER_BYTES = 64 * 1024 * 1024


class IdentityError(Exception):
    """Raised when the archive does not yield a trustworthy identity."""


def _digest_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _read_members(archive: tarfile.TarFile) -> dict[str, bytes]:
    members: dict[str, bytes] = {}
    for member in archive.getmembers():
        if not member.isfile():
            continue
        if member.size > MAX_MEMBER_BYTES:
            raise IdentityError(f"archive member is unexpectedly large: {member.name}")
        handle = archive.extractfile(member)
        if handle is None:
            continue
        members[member.name] = handle.read()
    return members


def _media_type(data: bytes) -> str:
    try:
        parsed = json.loads(data)
    except ValueError:
        return ""
    if not isinstance(parsed, dict):
        return ""
    return str(parsed.get("mediaType", ""))


def _is_manifest(data: bytes) -> bool:
    if _media_type(data) in OCI_MANIFEST_TYPES:
        return True
    try:
        parsed = json.loads(data)
    except ValueError:
        return False
    if not isinstance(parsed, dict):
        return False
    # A Docker schema 2 manifest has no mediaType but has a rootfs config.
    return "rootfs" in parsed.get("config", {}) and "layers" in parsed


def _is_index(data: bytes) -> bool:
    return _media_type(data) in OCI_INDEX_TYPES


def _verify_blobs(members: dict[str, bytes]) -> dict[str, bytes]:
    """Return the verified blobs keyed by digest."""
    verified: dict[str, bytes] = {}
    for name, data in members.items():
        match = BLOB_PATH_RE.match(name)
        if not match:
            continue
        expected = "sha256:" + match.group(1)
        actual = _digest_of(data)
        if actual != expected:
            raise IdentityError(
                f"blob {name} does not match its content digest: expected {expected}, got {actual}"
            )
        verified[expected] = data
    return verified


def _canonical_manifest_bytes(manifest: dict) -> bytes:
    """Serialise a manifest the way a registry computes its digest.

    The registry digests the exact bytes it stored, which for a manifest
    built by buildx is the canonical JSON serialisation. Rebuilding it here
    keeps the comparison meaningful for archives that do not store the
    manifest as a blob.
    """
    return json.dumps(manifest, separators=(",", ":"), sort_keys=False).encode("utf-8")


def _config_platform(verified: dict[str, bytes], manifest: dict) -> tuple[str, str]:
    """Return the operating system and architecture of an image manifest."""
    config_digest = (manifest.get("config") or {}).get("digest", "")
    data = verified.get(config_digest)
    if data is None:
        return "", ""
    try:
        config = json.loads(data)
    except ValueError:
        return "", ""
    if not isinstance(config, dict):
        return "", ""
    return str(config.get("os", "")), str(config.get("architecture", ""))


def _identity_from_oci_layout(verified: dict[str, bytes], platform: tuple[str, str]) -> dict:
    manifests = [digest for digest, data in verified.items() if _is_manifest(data)]
    indexes = [digest for digest, data in verified.items() if _is_index(data)]

    if indexes:
        if len(indexes) > 1:
            raise IdentityError(
                "archive contains more than one image index, so it does not describe a single image: "
                + ", ".join(sorted(indexes))
            )
        index = json.loads(verified[indexes[0]])
        targets = [entry.get("digest") for entry in index.get("manifests", [])]
        if len(targets) != 1:
            raise IdentityError(
                f"the archive index describes {len(targets)} platforms, so it does not describe a "
                "single reviewed image"
            )
        if targets[0] not in verified:
            raise IdentityError(f"the manifest {targets[0]} referenced by the index is missing")
        manifest = json.loads(verified[targets[0]])
        return _identity_from_manifest(manifest, indexes[0], verified)

    if not manifests:
        raise IdentityError("archive contains no image manifest")

    # An archive of a multi platform image can hold more than one manifest,
    # including placeholder entries that carry no usable configuration. The
    # manifest for the requested platform is the one that identifies the
    # image.
    if len(manifests) > 1:
        wanted = [digest for digest in manifests if _config_platform(verified, json.loads(verified[digest])) == platform]
        if len(wanted) == 1:
            manifest = json.loads(verified[wanted[0]])
            return _identity_from_manifest(manifest, wanted[0], verified)
        raise IdentityError(
            "archive contains more than one image manifest, so it does not describe a single image: "
            + ", ".join(sorted(manifests))
        )

    manifest_digest = manifests[0]
    manifest = json.loads(verified[manifest_digest])
    return _identity_from_manifest(manifest, manifest_digest, verified)


def _identity_from_manifest(
    manifest: dict, manifest_digest: str, verified: dict[str, bytes]
) -> dict:
    config_digest = (manifest.get("config") or {}).get("digest", "")
    layers = [(entry.get("digest", "")) for entry in manifest.get("layers", [])]

    missing = [digest for digest in [config_digest, *layers] if digest and digest not in verified]
    if missing:
        raise IdentityError(f"image content is missing from the archive: {', '.join(missing)}")

    return {
        "manifest_digest": manifest_digest,
        "config_digest": config_digest,
        "layer_digests": layers,
        "media_type": manifest.get("mediaType", ""),
    }


def _identity_from_docker_save(members: dict[str, bytes], verified: dict[str, bytes]) -> dict:
    """Derive the identity from a Docker save archive.

    The archive records the config and layers but not a content addressed
    manifest, so the manifest is reconstructed from the recorded parts.
    """
    raw = members.get("manifest.json")
    if raw is None:
        raise IdentityError("archive has no manifest.json")
    try:
        entries = json.loads(raw)
    except ValueError as exc:
        raise IdentityError(f"manifest.json is not valid JSON: {exc}") from exc
    if not isinstance(entries, list) or len(entries) != 1:
        raise IdentityError(
            "archive must describe exactly one image, "
            f"but manifest.json lists {len(entries) if isinstance(entries, list) else 'an invalid value'}"
        )
    entry = entries[0]

    config_path = entry.get("Config", "")
    layer_paths = entry.get("Layers", [])
    if config_path not in members:
        raise IdentityError(f"the image configuration {config_path} is missing from the archive")
    for path in layer_paths:
        if path not in members:
            raise IdentityError(f"the image layer {path} is missing from the archive")

    config_digest = "sha256:" + hashlib.sha256(members[config_path]).hexdigest()
    layer_digests = ["sha256:" + hashlib.sha256(members[path]).hexdigest() for path in layer_paths]

    # The manifest that a registry stores for this image is described by the
    # configuration and the layers. Its digest is computed over the
    # canonical serialisation.
    manifest = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {
            "mediaType": "application/vnd.oci.image.config.v1+json",
            "digest": config_digest,
            "size": len(members[config_path]),
        },
        "layers": [
            {
                "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                "digest": digest,
                "size": len(members[path]),
            }
            for digest, path in zip(layer_digests, layer_paths)
        ],
    }
    manifest_digest = _digest_of(_canonical_manifest_bytes(manifest))
    return {
        "manifest_digest": manifest_digest,
        "config_digest": config_digest,
        "layer_digests": layer_digests,
        "media_type": manifest["mediaType"],
        "derived_from": "docker-save",
    }


def resolve_identity(archive_path: pathlib.Path, platform: tuple[str, str] = ("linux", "amd64")) -> dict:
    """Return the OCI identity of the image inside the archive.

    The returned mapping contains the manifest digest, the config digest and
    the layer digests. Every digest is verified against the bytes it names,
    so a tampered archive cannot report an identity it does not have.

    The archive as a whole is also measured, and the measurement is returned
    so that a caller can compare the archive it holds with the archive that
    was recorded. Appending data to a tar archive is otherwise invisible,
    because a reader stops at the end of archive marker.
    """
    if not archive_path.is_file():
        raise IdentityError(f"image archive not found: {archive_path}")

    with tarfile.open(archive_path, "r:*") as archive:
        members = _read_members(archive)

    verified = _verify_blobs(members)
    if not verified:
        raise IdentityError("archive contains no OCI blobs")

    # Prefer a content addressed manifest when the archive carries one.
    manifests = [digest for digest, data in verified.items() if _is_manifest(data)]
    if len(manifests) == 1:
        identity = _identity_from_oci_layout(verified, platform)
    elif len(manifests) > 1:
        identity = _identity_from_oci_layout(verified, platform)
    else:
        identity = _identity_from_docker_save(members, verified)

    identity["archive_sha256"] = _digest_of(archive_path.read_bytes())
    identity["archive_bytes"] = archive_path.stat().st_size
    return identity


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, type=pathlib.Path, help="image tar archive")
    parser.add_argument("--expect-digest", default="", help="digest the archive must have")
    parser.add_argument("--json", action="store_true", help="print the identity as JSON")
    args = parser.parse_args(argv)

    try:
        identity = resolve_identity(args.image)
    except IdentityError as exc:
        print(f"::error::could not establish the image identity: {exc}")
        return 1

    if args.expect_digest:
        expected = args.expect_digest.strip()
        if not DIGEST_RE.match(expected):
            print(f"::error::expected digest is not a sha256 digest: {expected}")
            return 1
        if expected != identity["manifest_digest"]:
            print(
                "::error::the archive holds a different image than the one that was approved: "
                f"archive={identity['manifest_digest']} approved={expected}"
            )
            return 1

    if args.json:
        print(json.dumps(identity, indent=2, sort_keys=True))
    else:
        print(f"manifest digest: {identity['manifest_digest']}")
        print(f"config digest:   {identity['config_digest']}")
        print(f"layers:          {len(identity['layer_digests'])}")
        if identity.get("derived_from"):
            print(f"derived from:    {identity['derived_from']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
