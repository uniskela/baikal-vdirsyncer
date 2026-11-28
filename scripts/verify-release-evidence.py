#!/usr/bin/env python3
"""Verify a release evidence bundle before anything is published.

Every check aborts with a non-zero status, so the calling job fails closed
rather than continuing with partial or missing evidence.

The checks are:

* the bundle describes exactly one image and names an OCI manifest digest;
* the digest matches the digest that was requested for publication;
* the source commit matches the commit that was reviewed;
* the image archive is present, holds a single image, and its manifest
  digest is the one the bundle claims;
* every referenced audit report is present and matches its recorded
  checksum;
* the checksum file covers the bundle and the reports and matches them;
* the image has no unresolved high or critical vulnerability findings.

There is deliberately no signature check. A signing key that the workflow
can read is not an independent trust root. See
docs/release-procedure.md for the threat model this design assumes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from oci_identity import IdentityError, resolve_identity  # noqa: E402

DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")

REQUIRED_REPORTS = ("findings.json", "sbom.cdx.json", "licenses.json", "image-id.txt")


def fail(message: str) -> None:
    print(f"::error::release evidence check failed: {message}")
    raise SystemExit(1)


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(path: pathlib.Path) -> dict:
    if not path.is_file():
        fail(f"evidence manifest not found: {path}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"evidence manifest is not readable JSON: {exc}")
    if not isinstance(manifest, dict):
        fail("evidence manifest must be a JSON object")
    return manifest


def check_identity(manifest: dict, expected_digest: str, expected_sha: str) -> str:
    digest = str(manifest.get("image_digest", "")).strip()
    if not DIGEST_RE.match(digest):
        fail(f"the evidence bundle does not name a valid OCI manifest digest: {digest!r}")

    if expected_digest and digest != expected_digest.strip():
        fail(
            "the evidence bundle describes a different image than the one requested for publication: "
            f"bundle={digest} requested={expected_digest}"
        )

    source_sha = str(manifest.get("source_sha", "")).strip()
    if not SHA_RE.match(source_sha):
        fail(f"the evidence bundle does not name a valid source commit: {source_sha!r}")
    if expected_sha and source_sha != expected_sha.strip():
        fail(
            "the evidence bundle was produced from a different commit than the one under review: "
            f"bundle={source_sha} expected={expected_sha}"
        )

    return digest


def check_checksums(evidence_dir: pathlib.Path, manifest_path: pathlib.Path, manifest: dict) -> None:
    """Verify the checksum file and the recorded report checksums."""
    sums_path = evidence_dir / "SHA256SUMS"
    if not sums_path.is_file():
        fail("the evidence bundle has no SHA256SUMS file")

    recorded: dict[str, str] = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            fail(f"malformed line in SHA256SUMS: {line!r}")
        recorded[parts[1].strip().lstrip("*")] = parts[0].strip()

    if manifest_path.name not in recorded:
        fail("SHA256SUMS does not cover the evidence manifest")
    actual = sha256_file(manifest_path)
    if recorded[manifest_path.name] != actual:
        fail(
            "the evidence manifest does not match its recorded checksum: "
            f"expected={recorded[manifest_path.name]} actual={actual}"
        )

    for name in REQUIRED_REPORTS:
        path = evidence_dir / name
        if not path.is_file():
            fail(f"audit report {name!r} is missing from the evidence bundle")
        if name not in recorded:
            fail(f"SHA256SUMS does not cover the audit report {name!r}")
        if recorded[name] != sha256_file(path):
            fail(f"audit report {name!r} does not match its recorded checksum")

    reports = manifest.get("reports")
    if not isinstance(reports, dict) or not reports:
        fail("the evidence bundle does not record any audit report")
    for name, info in reports.items():
        if not isinstance(info, dict):
            fail(f"the recorded entry for audit report {name!r} is malformed")
        path = evidence_dir / name
        if not path.is_file():
            fail(f"audit report {name!r} is missing from the evidence bundle")
        if info.get("sha256") != sha256_file(path):
            fail(f"audit report {name!r} does not match the checksum recorded in the bundle")


def check_image(evidence_dir: pathlib.Path, image_archive: pathlib.Path, manifest: dict, expected_digest: str) -> None:
    """Verify the archived image is the image the bundle describes."""
    if not image_archive.is_file():
        fail(f"the image archive is missing from the evidence bundle: {image_archive}")

    recorded = manifest.get("image_archive")
    if not isinstance(recorded, dict):
        fail("the evidence bundle does not record the image archive")
    if recorded.get("sha256") != sha256_file(image_archive):
        fail(
            "the image archive does not match the checksum recorded in the bundle: "
            f"expected={recorded.get('sha256')} actual={sha256_file(image_archive)}"
        )

    try:
        identity = resolve_identity(image_archive)
    except IdentityError as exc:
        fail(f"could not establish the identity of the archived image: {exc}")

    if identity["manifest_digest"] != expected_digest:
        fail(
            "the archived image is not the image the evidence bundle describes: "
            f"archive={identity['manifest_digest']} bundle={expected_digest}"
        )


def check_audit_findings(manifest: dict, waiver: dict | None = None) -> None:
    """Fail closed on high or critical vulnerabilities.

    A waiver is an explicit, recorded decision to publish an image that
    still carries findings. It names the severity and the number of
    findings it covers, so a waiver for one image does not silently cover
    a different or larger set of findings.
    """
    findings = manifest.get("vulnerabilities")
    if not isinstance(findings, dict):
        fail("the evidence bundle does not contain the vulnerability summary")

    for severity in ("CRITICAL", "HIGH"):
        count = findings.get(severity)
        if not isinstance(count, int):
            fail(f"the vulnerability summary is missing a {severity} count")
        if count <= 0:
            continue
        if waiver is None:
            fail(
                f"the image has {count} {severity} vulnerability findings; "
                "publication is blocked until they are resolved or explicitly waived"
            )
        if waiver.get("severity") != severity:
            fail(
                f"the waiver covers {waiver.get('severity')} findings, but the image has "
                f"{count} {severity} findings"
            )
        if waiver.get("count") != count:
            fail(
                f"the waiver covers {waiver.get('count')} findings, but the image has {count} "
                f"{severity} findings; the waiver does not apply"
            )
        print(
            f"::warning::the image has {count} {severity} vulnerability findings that are "
            "covered by an explicit waiver"
        )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=pathlib.Path)
    parser.add_argument("--evidence-dir", required=True, type=pathlib.Path)
    parser.add_argument("--image", required=True, type=pathlib.Path, help="archived image")
    parser.add_argument("--digest", required=True, help="digest requested for publication")
    parser.add_argument("--source-sha", default="", help="commit under review")
    parser.add_argument(
        "--waiver",
        default="",
        help="explicit waiver for vulnerability findings, as severity:count, e.g. HIGH:7",
    )
    args = parser.parse_args(argv)

    waiver = None
    if args.waiver:
        severity, _, count = args.waiver.partition(":")
        try:
            waiver = {"severity": severity.strip(), "count": int(count.strip())}
        except ValueError:
            fail(f"the waiver must look like severity:count, not {args.waiver!r}")

    manifest = load_manifest(args.manifest)
    digest = check_identity(manifest, args.digest, args.source_sha)
    check_checksums(args.evidence_dir, args.manifest, manifest)
    check_image(args.evidence_dir, args.image, manifest, digest)
    check_audit_findings(manifest, waiver)

    print(f"release evidence verified for {digest}")
    print(f"source commit {manifest.get('source_sha')} from {manifest.get('source_ref')}")
    print(f"build run {manifest.get('workflow_run_id')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
