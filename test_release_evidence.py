#!/usr/bin/env python3
"""Tests for the release evidence generation and verification scripts.

These cover the fail-closed behaviour of the publication gate: missing
evidence, tampered digests, mismatched source commits, unsigned manifests and
images with unresolved high or critical vulnerabilities must all be rejected.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parent / "scripts"
GENERATE = SCRIPTS / "generate-release-evidence.py"
VERIFY = SCRIPTS / "verify-release-evidence.py"

KEY = "test-release-signing-key"
DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64
SOURCE_SHA = "1" * 40


def run(script: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class ReleaseEvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.evidence = self.dir / "evidence"
        self.evidence.mkdir()
        (self.evidence / "findings.json").write_text(
            json.dumps(
                {
                    "Results": [
                        {
                            "Vulnerabilities": [
                                {"Severity": "LOW", "VulnerabilityID": "CVE-2020-0001"},
                                {"Severity": "MEDIUM", "VulnerabilityID": "CVE-2020-0002"},
                            ],
                            "Packages": [{"License": "MIT", "Name": "example"}],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        (self.evidence / "sbom.cdx.json").write_text(
            json.dumps({"bomFormat": "CycloneDX", "components": []}), encoding="utf-8"
        )
        (self.evidence / "licenses.json").write_text(
            json.dumps({"licenses": ["MIT"]}), encoding="utf-8"
        )
        self.manifest = self.dir / "release-evidence.json"

    def generate(self, digest: str = DIGEST, key: str = KEY, source_sha: str = SOURCE_SHA) -> subprocess.CompletedProcess:
        return run(
            GENERATE,
            "--image-ref", "ghcr.io/uniskela/baikal-vdirsyncer:sha-" + source_sha,
            "--image-digest", digest,
            "--source-sha", source_sha,
            "--source-ref", "refs/heads/main",
            "--run-id", "12345",
            "--base-digest", "sha256:" + "c" * 64,
            "--evidence-dir", str(self.evidence),
            "--output", str(self.manifest),
            "--key", key,
        )

    def verify(self, digest: str = DIGEST, key: str = KEY, source_sha: str = "") -> subprocess.CompletedProcess:
        return run(
            VERIFY,
            "--manifest", str(self.manifest),
            "--evidence-dir", str(self.evidence),
            "--digest", digest,
            "--source-sha", source_sha,
            "--key", key,
        )

    # --- generation -----------------------------------------------------

    def test_generation_succeeds_and_binds_digest(self) -> None:
        result = self.generate()
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads(self.manifest.read_text())
        self.assertEqual(manifest["image_digest"], DIGEST)
        self.assertEqual(manifest["source_sha"], SOURCE_SHA)
        self.assertIn("signature", manifest)
        self.assertEqual(manifest["vulnerabilities"]["HIGH"], 0)
        self.assertEqual(manifest["vulnerabilities"]["CRITICAL"], 0)

    def test_generation_without_key_fails_closed(self) -> None:
        result = self.generate(key="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("signing key", result.stdout + result.stderr)

    def test_generation_missing_artifact_fails_closed(self) -> None:
        (self.evidence / "sbom.cdx.json").unlink()
        result = self.generate()
        self.assertNotEqual(result.returncode, 0)

    # --- verification ---------------------------------------------------

    def test_verification_accepts_matching_evidence(self) -> None:
        self.assertEqual(self.generate().returncode, 0)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verification_rejects_digest_mismatch(self) -> None:
        self.generate()
        result = self.verify(digest=OTHER_DIGEST)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stdout + result.stderr)

    def test_verification_rejects_source_sha_mismatch(self) -> None:
        self.generate()
        result = self.verify(source_sha="2" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("different source commit", result.stdout + result.stderr)

    def test_verification_rejects_wrong_signing_key(self) -> None:
        self.generate()
        result = self.verify(key="attacker-key")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("signature does not verify", result.stdout + result.stderr)

    def test_verification_rejects_tampered_manifest(self) -> None:
        self.generate()
        manifest = json.loads(self.manifest.read_text())
        manifest["image_digest"] = OTHER_DIGEST
        self.manifest.write_text(json.dumps(manifest))
        result = self.verify(digest=OTHER_DIGEST)
        self.assertNotEqual(result.returncode, 0)

    def test_verification_rejects_missing_manifest(self) -> None:
        self.generate()
        self.manifest.unlink()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)

    def test_verification_rejects_missing_artifact(self) -> None:
        self.generate()
        (self.evidence / "sbom.cdx.json").unlink()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing from the evidence bundle", result.stdout + result.stderr)

    def test_verification_rejects_modified_artifact(self) -> None:
        self.generate()
        (self.evidence / "findings.json").write_text(
            json.dumps({"Results": [{"Vulnerabilities": []}]}), encoding="utf-8"
        )
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match its recorded digest", result.stdout + result.stderr)

    def test_verification_requires_a_key(self) -> None:
        self.generate()
        result = self.verify(key="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no release signing key", result.stdout + result.stderr)

    def test_verification_rejects_high_severity_findings(self) -> None:
        (self.evidence / "findings.json").write_text(
            json.dumps(
                {"Results": [{"Vulnerabilities": [{"Severity": "HIGH"}], "Packages": []}]}
            ),
            encoding="utf-8",
        )
        self.generate()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HIGH vulnerability", result.stdout + result.stderr)

    def test_verification_rejects_critical_severity_findings(self) -> None:
        (self.evidence / "findings.json").write_text(
            json.dumps(
                {"Results": [{"Vulnerabilities": [{"Severity": "CRITICAL"}], "Packages": []}]}
            ),
            encoding="utf-8",
        )
        self.generate()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CRITICAL vulnerability", result.stdout + result.stderr)

    def test_verification_accepts_bare_hex_digest(self) -> None:
        self.generate()
        result = self.verify(digest=DIGEST.split(":", 1)[1])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verification_rejects_malformed_digest(self) -> None:
        self.generate()
        result = self.verify(digest="not-a-digest")
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
