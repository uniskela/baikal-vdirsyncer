#!/usr/bin/env python3
"""Fail-closed verification of release publication evidence.

The publication gate relies on this script to prove that the image about to be
promoted is the exact image that was built, tested and audited earlier, and
that the audit evidence (vulnerability findings, licence report, SBOM and
provenance) belongs to that same image.

Every check raises SystemExit with a non-zero status so that the calling
workflow job fails closed rather than continuing with partial evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import pathlib
import re
import sys

DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")

# Fields that must be present in the evidence manifest and must be non-empty.
REQUIRED_STRINGS = (
    "image_ref",
    "image_digest",
    "source_sha",
    "source_ref",
    "workflow_run_id",
    "built_at",
)
REQUIRED_OBJECTS = ("provenance", "sbom")


def fail(message: str) -> "NoReturn":  # type: ignore[valid-type]
    print(f"::error::release evidence check failed: {message}")
    raise SystemExit(1)


def normalise_digest(value: str) -> str:
    """Accept either a bare hex digest or a sha256:<hex> digest."""
    value = value.strip()
    if DIGEST_RE.match(value):
        return value
    if re.match(r"^[0-9a-f]{64}$", value):
        return f"sha256:{value}"
    fail(f"not a valid sha256 image digest: {value!r}")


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


def check_fields(manifest: dict) -> None:
    for key in REQUIRED_STRINGS:
        value = manifest.get(key)
        if not isinstance(value, str) or not value.strip():
            fail(f"evidence manifest is missing required field {key!r}")
    for key in REQUIRED_OBJECTS:
        value = manifest.get(key)
        if not isinstance(value, dict) or not value:
            fail(f"evidence manifest is missing required object {key!r}")


def check_digest(manifest: dict, expected_digest: str, expected_sha: str) -> str:
    manifest_digest = normalise_digest(manifest["image_digest"])
    expected_digest = normalise_digest(expected_digest)

    if manifest_digest != expected_digest:
        fail(
            "reviewed image digest does not match the digest requested for promotion: "
            f"evidence={manifest_digest} requested={expected_digest}"
        )

    if not SHA_RE.match(manifest["source_sha"].strip()):
        fail(f"evidence source_sha is not a git commit sha: {manifest['source_sha']!r}")

    if expected_sha and manifest["source_sha"].strip() != expected_sha.strip():
        fail(
            "evidence was produced from a different source commit than the one under review: "
            f"evidence={manifest['source_sha']} expected={expected_sha}"
        )

    return manifest_digest


def check_signature(manifest: dict, path: pathlib.Path, secret: str) -> None:
    """Verify the HMAC over the canonical manifest body.

    The signature binds the evidence to the maintainer-held key so that a
    third party cannot forge evidence for an image that was never reviewed.
    """
    signature = manifest.get("signature")
    if not isinstance(signature, str) or not signature.strip():
        fail("evidence manifest is missing the release signature")

    body = canonical_body(manifest)
    expected = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature.strip().lower()):
        fail("release evidence signature does not verify against the release key")

    # The signature must cover the artefact digests too, not only the manifest
    # fields, otherwise the reports could be swapped after signing.
    for name, info in manifest.get("artifacts", {}).items():
        if not isinstance(info, dict):
            fail(f"artifact entry {name!r} is malformed")
        for field in ("sha256", "bytes"):
            if field not in info:
                fail(f"artifact entry {name!r} is missing {field!r}")


def canonical_body(manifest: dict) -> str:
    body = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def check_artifacts(manifest: dict, evidence_dir: pathlib.Path) -> None:
    """Verify the referenced report files exist and match their recorded digests."""
    artifacts = manifest.get("artifacts")
    if not artifacts:
        fail("evidence manifest does not reference any audit artifacts")
    for name, info in artifacts.items():
        path = evidence_dir / name
        if not path.is_file():
            fail(f"audit artifact {name!r} is missing from the evidence bundle")
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != info["sha256"]:
            fail(
                f"audit artifact {name!r} does not match its recorded digest: "
                f"expected={info['sha256']} actual={digest}"
            )
        if len(data) != info["bytes"]:
            fail(f"audit artifact {name!r} does not match its recorded size")


def check_audit_findings(manifest: dict, evidence_dir: pathlib.Path) -> None:
    """Fail closed on high or critical vulnerabilities in the promoted image."""
    findings = manifest.get("vulnerabilities", {})
    if not isinstance(findings, dict):
        fail("evidence manifest does not contain the vulnerability summary")
    for severity in ("CRITICAL", "HIGH"):
        count = findings.get(severity)
        if not isinstance(count, int):
            fail(f"vulnerability summary is missing a {severity} count")
        if count > 0:
            fail(
                f"image has {count} {severity} vulnerability findings; "
                "publication is blocked until they are resolved or explicitly waived"
            )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=pathlib.Path)
    parser.add_argument("--evidence-dir", required=True, type=pathlib.Path)
    parser.add_argument("--digest", required=True, help="image digest requested for promotion")
    parser.add_argument("--source-sha", default="", help="commit sha under review")
    parser.add_argument("--key", default="", help="release signing key (HMAC secret)")
    args = parser.parse_args(argv)

    manifest = load_manifest(args.manifest)
    check_fields(manifest)

    digest = check_digest(manifest, args.digest, args.source_sha)

    if args.key:
        check_signature(manifest, args.manifest, args.key)
    else:
        fail("no release signing key was provided; refusing to publish unverified evidence")

    check_artifacts(manifest, args.evidence_dir)
    check_audit_findings(manifest, args.evidence_dir)

    print(f"release evidence verified for {digest}")
    print(f"source commit {manifest['source_sha']} from {manifest['source_ref']}")
    print(f"build run {manifest['workflow_run_id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
