#!/usr/bin/env python3
"""Generate the release evidence manifest for a built and audited image.

The manifest binds a single immutable OCI image digest to the audit artefacts
produced for it (vulnerability findings, licence report, SBOM and provenance).
The release workflow verifies this manifest before it promotes anything, so a
promotion can only ever reference an image whose evidence was reviewed.

The manifest is signed with an HMAC key so that evidence cannot be forged by
anyone who cannot read the release key.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import pathlib
import sys


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalise_digest(value: str) -> str:
    value = value.strip()
    if value.startswith("sha256:"):
        return value
    return f"sha256:{value}"


def count_severities(findings_path: pathlib.Path) -> dict:
    """Count vulnerability findings per severity from the Trivy JSON report."""
    data = json.loads(findings_path.read_text(encoding="utf-8"))
    counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0, "UNKNOWN": 0}
    for result in data.get("Results") or []:
        for vulnerability in result.get("Vulnerabilities") or []:
            severity = str(vulnerability.get("Severity", "UNKNOWN")).upper()
            if severity in counts:
                counts[severity] += 1
            else:
                counts["UNKNOWN"] += 1
    return counts


def licence_inventory(findings_path: pathlib.Path) -> dict:
    """Summarise the licences Trivy detected in the image."""
    data = json.loads(findings_path.read_text(encoding="utf-8"))
    licences: dict[str, int] = {}
    for result in data.get("Results") or []:
        for package in result.get("Packages") or []:
            licence = package.get("License") or "UNKNOWN"
            licences[licence] = licences.get(licence, 0) + 1
    return licences


def build_provenance(
    image_ref: str,
    image_digest: str,
    source_sha: str,
    source_ref: str,
    run_id: str,
    base_digest: str,
) -> dict:
    """Describe how the image was produced.

    This mirrors the provenance that a signed build would attest to, so that
    the release record can state where the image came from without requiring a
    build-time signing key inside the unprivileged CI build.
    """
    return {
        "builder": "github-actions",
        "build_type": "docker-build",
        "image_ref": image_ref,
        "image_digest": image_digest,
        "source_sha": source_sha,
        "source_ref": source_ref,
        "workflow_run_id": run_id,
        "base_image_digest": base_digest,
        "rebuild": "never; the promoted image is referenced by digest and is not rebuilt",
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-ref", required=True)
    parser.add_argument("--image-digest", required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-ref", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--base-digest", default="")
    parser.add_argument("--evidence-dir", required=True, type=pathlib.Path)
    parser.add_argument("--output", required=True, type=pathlib.Path)
    parser.add_argument("--key", default="", help="release signing key (HMAC secret)")
    args = parser.parse_args(argv)

    evidence_dir = args.evidence_dir
    findings = evidence_dir / "findings.json"
    sbom = evidence_dir / "sbom.cdx.json"
    licences = evidence_dir / "licenses.json"

    for required in (findings, sbom, licences):
        if not required.is_file():
            print(f"::error::missing audit artefact: {required}")
            return 1

    image_digest = normalise_digest(args.image_digest)

    artifacts = {}
    for name in ("findings.json", "sbom.cdx.json", "licenses.json"):
        path = evidence_dir / name
        if not path.is_file():
            print(f"::error::missing audit artefact: {path}")
            return 1
        artifacts[name] = {
            "sha256": sha256_file(path),
            "bytes": path.stat().st_size,
        }

    provenance = build_provenance(
        image_ref=args.image_ref,
        image_digest=image_digest,
        source_sha=args.source_sha,
        source_ref=args.source_ref,
        run_id=args.run_id,
        base_digest=args.base_digest,
    )
    (evidence_dir / "provenance.json").write_text(
        json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    # The provenance file is written after the digest scan, so record it again.
    artifacts["provenance.json"] = {
        "sha256": sha256_file(evidence_dir / "provenance.json"),
        "bytes": (evidence_dir / "provenance.json").stat().st_size,
    }

    manifest = {
        "schema": "baikal-vdirsyncer/release-evidence/v1",
        "image_ref": args.image_ref,
        "image_digest": image_digest,
        "source_sha": args.source_sha,
        "source_ref": args.source_ref,
        "workflow_run_id": args.run_id,
        "built_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "artifacts": artifacts,
        "provenance": provenance,
        "sbom": json.loads(sbom.read_text(encoding="utf-8")),
        "vulnerabilities": count_severities(findings),
        "licenses": licence_inventory(findings),
    }

    body = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    if not args.key:
        print("::error::no release signing key was provided; evidence cannot be signed")
        return 1
    manifest["signature"] = hmac.new(
        args.key.encode("utf-8"), body.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote release evidence manifest to {args.output}")
    print(f"image digest {image_digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
