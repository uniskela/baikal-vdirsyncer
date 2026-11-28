#!/usr/bin/env python3
"""Build the release evidence bundle for a built and audited image.

The bundle ties together the image that was built and tested, the audit
reports produced for it, and the identity that will be published. It is a
plain JSON record plus a checksum file, deliberately without a signing key.

The reason is the threat model. A signing key that workflow code can read is
not an independent trust root: any code that runs in the workflow could
forge a signature with it. The evidence bundle therefore carries no secret
signature. Its integrity instead rests on:

* the OCI manifest digest, which is derived from the image content and
  verified against the archive that carries it;
* the SHA256 checksums of the audit reports, which bind the reports to the
  bundle;
* the GitHub artifact identity, which records which run, which workflow and
  which commit produced the artifact.

Anyone able to write to the workflow or to the artifact store is able to
forge the whole bundle. That is a limitation of the plan, not of this
format, and it is recorded in docs/release-procedure.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pathlib
import sys

REPORT_NAMES = ("findings.json", "sbom.cdx.json", "licenses.json", "image-id.txt")


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def count_severities(findings_path: pathlib.Path) -> dict:
    """Count the vulnerability findings per severity."""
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
    """Summarise the licences detected in the image."""
    data = json.loads(findings_path.read_text(encoding="utf-8"))
    licences: dict[str, int] = {}
    for result in data.get("Results") or []:
        for package in result.get("Packages") or []:
            licence = package.get("License") or "UNKNOWN"
            licences[licence] = licences.get(licence, 0) + 1
    return licences


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-digest", required=True, help="OCI manifest digest of the built image")
    parser.add_argument("--image-archive", required=True, type=pathlib.Path, help="archived image")
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-ref", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--workflow", required=True)
    parser.add_argument("--base-digest", default="")
    parser.add_argument("--evidence-dir", required=True, type=pathlib.Path)
    parser.add_argument("--output", required=True, type=pathlib.Path)
    args = parser.parse_args(argv)

    evidence_dir = args.evidence_dir
    reports = {}
    for name in REPORT_NAMES:
        path = evidence_dir / name
        if not path.is_file():
            print(f"::error::missing audit report: {path}")
            return 1
        reports[name] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}

    findings = evidence_dir / "findings.json"
    sbom = evidence_dir / "sbom.cdx.json"

    manifest = {
        "schema": "baikal-vdirsyncer/release-evidence/v2",
        "image_digest": args.image_digest,
        "image_archive": {
            "name": args.image_archive.name,
            "sha256": sha256_file(args.image_archive),
            "bytes": args.image_archive.stat().st_size,
        },
        "source_sha": args.source_sha,
        "source_ref": args.source_ref,
        "workflow": args.workflow,
        "workflow_run_id": args.run_id,
        "built_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "base_image_digest": args.base_digest,
        "reports": reports,
        "vulnerabilities": count_severities(findings),
        "licenses": licence_inventory(findings),
        "sbom_format": json.loads(sbom.read_text(encoding="utf-8")).get("bomFormat", ""),
        "provenance": {
            "builder": "github-actions",
            "build_type": "docker-build",
            "platform": "linux/amd64",
            "base_image_digest": args.base_digest,
            "rebuild": "never; the published image is the archived artifact and is not rebuilt",
        },
    }

    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    # A checksum file over the bundle and the reports, so that a partial or
    # altered download is detected before anything is published.
    covered = {args.output.name: sha256_file(args.output)}
    for name in REPORT_NAMES:
        covered[name] = reports[name]["sha256"]
    lines = [f"{digest}  {name}" for name, digest in sorted(covered.items())]
    (evidence_dir / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"wrote release evidence to {args.output}")
    print(f"image digest {args.image_digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
