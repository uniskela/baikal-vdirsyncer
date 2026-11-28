#!/usr/bin/env python3
"""Tests for the release evidence bundle and its verification.

These cover the fail closed behaviour of the publication gate: missing
evidence, altered evidence, a mismatched digest or commit, an archive that
does not hold the approved image, and images with unresolved high or
critical vulnerabilities must all be rejected.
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
IDENTITY = SCRIPTS / "oci_identity.py"

KEY = "test-release-key"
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
        self.image = self.dir / "image.tar"

        (self.evidence / "findings.json").write_text(
            json.dumps(
                {
                    "Results": [
                        {
                            "Vulnerabilities": [
                                {"Severity": "LOW", "VulnerabilityID": "CVE-2024-0001"},
                                {"Severity": "MEDIUM", "VulnerabilityID": "CVE-2024-0002"},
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
        (self.evidence / "image-id.txt").write_text("sha256:local\n", encoding="utf-8")

        # A minimal archive that the identity tooling can read. It is built
        # by the same fixture builder the end to end harness uses.
        self.archive_digest = self._build_archive()

        self.manifest = self.evidence / "release-evidence.json"

    def _build_archive(self) -> str:
        # The archive builder is not part of the repository, so a small
        # archive is assembled here directly.
        import hashlib
        import io
        import tarfile

        def digest(data: bytes) -> str:
            return "sha256:" + hashlib.sha256(data).hexdigest()

        config = json.dumps(
            {"architecture": "amd64", "os": "linux", "rootfs": {"type": "layers", "diff_ids": []}},
            separators=(",", ":"),
        ).encode("utf-8")
        config_digest = digest(config)
        layer = b"layer"
        layer_digest = digest(layer)
        manifest = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "digest": config_digest,
                "size": len(config),
            },
            "layers": [
                {
                    "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                    "digest": layer_digest,
                    "size": len(layer),
                }
            ],
        }
        manifest_bytes = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
        manifest_digest = digest(manifest_bytes)

        blobs = {config_digest: config, layer_digest: layer, manifest_digest: manifest_bytes}
        with tarfile.open(self.image, "w") as archive:
            for name, data in blobs.items():
                info = tarfile.TarInfo(name=f"blobs/sha256/{name.split(':', 1)[1]}")
                info.size = len(data)
                info.mtime = 0
                archive.addfile(info, io.BytesIO(data))
        return manifest_digest

    def generate(self, digest: str | None = None, source_sha: str = SOURCE_SHA) -> subprocess.CompletedProcess:
        return run(
            GENERATE,
            "--image-digest", digest or self.archive_digest,
            "--image-archive", str(self.image),
            "--source-sha", source_sha,
            "--source-ref", "refs/heads/main",
            "--run-id", "4242",
            "--workflow", "Build, Test and Audit Image",
            "--base-digest", "sha256:" + "c" * 64,
            "--evidence-dir", str(self.evidence),
            "--output", str(self.manifest),
        )

    def verify(self, digest: str | None = None, source_sha: str = "", waiver: str = "") -> subprocess.CompletedProcess:
        args = [
            "--manifest", str(self.manifest),
            "--evidence-dir", str(self.evidence),
            "--image", str(self.image),
            "--digest", digest or self.archive_digest,
            "--source-sha", source_sha,
        ]
        if waiver:
            args += ["--waiver", waiver]
        return run(VERIFY, *args)

    # --- generation -----------------------------------------------------

    def test_generation_succeeds_and_binds_the_identity(self) -> None:
        result = self.generate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        manifest = json.loads(self.manifest.read_text())
        self.assertEqual(manifest["image_digest"], self.archive_digest)
        self.assertEqual(manifest["source_sha"], SOURCE_SHA)
        self.assertIn("image_archive", manifest)
        self.assertEqual(manifest["vulnerabilities"]["HIGH"], 0)
        self.assertEqual(manifest["vulnerabilities"]["CRITICAL"], 0)
        self.assertTrue((self.evidence / "SHA256SUMS").is_file())

    def test_generation_without_an_archive_fails_closed(self) -> None:
        self.image.unlink()
        result = self.generate()
        self.assertNotEqual(result.returncode, 0)

    def test_generation_missing_a_report_fails_closed(self) -> None:
        (self.evidence / "sbom.cdx.json").unlink()
        result = self.generate()
        self.assertNotEqual(result.returncode, 0)

    # --- verification ---------------------------------------------------

    def test_verification_accepts_matching_evidence(self) -> None:
        self.assertEqual(self.generate().returncode, 0)
        result = self.verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verification_rejects_a_digest_mismatch(self) -> None:
        self.generate()
        result = self.verify(digest=OTHER_DIGEST)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("different image", result.stdout + result.stderr)

    def test_verification_rejects_a_commit_mismatch(self) -> None:
        self.generate()
        result = self.verify(source_sha="2" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("different commit", result.stdout + result.stderr)

    def test_verification_rejects_a_missing_manifest(self) -> None:
        self.generate()
        self.manifest.unlink()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)

    def test_verification_rejects_a_missing_report(self) -> None:
        self.generate()
        (self.evidence / "findings.json").unlink()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing from the evidence bundle", result.stdout + result.stderr)

    def test_verification_rejects_an_altered_report(self) -> None:
        self.generate()
        (self.evidence / "findings.json").write_text(
            json.dumps({"Results": [{"Vulnerabilities": []}]}), encoding="utf-8"
        )
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stdout + result.stderr)

    def test_verification_rejects_an_altered_manifest(self) -> None:
        self.generate()
        manifest = json.loads(self.manifest.read_text())
        manifest["image_digest"] = OTHER_DIGEST
        self.manifest.write_text(json.dumps(manifest))
        result = self.verify(digest=OTHER_DIGEST)
        self.assertNotEqual(result.returncode, 0)

    def test_verification_rejects_an_altered_checksum_file(self) -> None:
        self.generate()
        sums = self.evidence / "SHA256SUMS"
        sums.write_text("0" * 64 + "  release-evidence.json\n")
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)

    def test_verification_rejects_a_missing_archive(self) -> None:
        self.generate()
        self.image.unlink()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing", result.stdout + result.stderr)

    def test_verification_rejects_an_altered_archive(self) -> None:
        self.generate()
        # Appending to a tar is otherwise invisible, because a reader stops
        # at the end of archive marker.
        with self.image.open("ab") as handle:
            handle.write(b"tamper")
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stdout + result.stderr)

    def test_verification_rejects_high_severity_findings(self) -> None:
        (self.evidence / "findings.json").write_text(
            json.dumps({"Results": [{"Vulnerabilities": [{"Severity": "HIGH"}], "Packages": []}]}),
            encoding="utf-8",
        )
        self.generate()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HIGH vulnerability", result.stdout + result.stderr)

    def test_verification_rejects_critical_severity_findings(self) -> None:
        (self.evidence / "findings.json").write_text(
            json.dumps({"Results": [{"Vulnerabilities": [{"Severity": "CRITICAL"}], "Packages": []}]}),
            encoding="utf-8",
        )
        self.generate()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CRITICAL vulnerability", result.stdout + result.stderr)

    def test_verification_accepts_a_matching_waiver(self) -> None:
        (self.evidence / "findings.json").write_text(
            json.dumps({"Results": [{"Vulnerabilities": [{"Severity": "HIGH"}], "Packages": []}]}),
            encoding="utf-8",
        )
        self.generate()
        result = self.verify(waiver="HIGH:1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verification_rejects_a_waiver_for_the_wrong_count(self) -> None:
        (self.evidence / "findings.json").write_text(
            json.dumps({"Results": [{"Vulnerabilities": [{"Severity": "HIGH"}], "Packages": []}]}),
            encoding="utf-8",
        )
        self.generate()
        result = self.verify(waiver="HIGH:5")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("waiver does not apply", result.stdout + result.stderr)

    def test_verification_rejects_a_waiver_for_the_wrong_severity(self) -> None:
        (self.evidence / "findings.json").write_text(
            json.dumps({"Results": [{"Vulnerabilities": [{"Severity": "HIGH"}], "Packages": []}]}),
            encoding="utf-8",
        )
        self.generate()
        result = self.verify(waiver="CRITICAL:1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("waiver covers", result.stdout + result.stderr)

    def test_verification_rejects_a_malformed_waiver(self) -> None:
        self.generate()
        result = self.verify(waiver="HIGH")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("severity:count", result.stdout + result.stderr)

    def test_verification_rejects_a_malformed_digest(self) -> None:
        self.generate()
        result = self.verify(digest="not-a-digest")
        self.assertNotEqual(result.returncode, 0)


class OciIdentityTest(unittest.TestCase):
    """The identity tooling must refuse archives it cannot vouch for."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_missing_archive_is_refused(self) -> None:
        result = run(IDENTITY, "--image", str(self.dir / "absent.tar"))
        self.assertNotEqual(result.returncode, 0)

    def test_a_file_that_is_not_an_archive_is_refused(self) -> None:
        path = self.dir / "notatar"
        path.write_bytes(b"this is not a tar archive")
        result = run(IDENTITY, "--image", str(path))
        self.assertNotEqual(result.returncode, 0)

    def test_an_archive_without_blobs_is_refused(self) -> None:
        import io
        import tarfile

        path = self.dir / "empty.tar"
        with tarfile.open(path, "w") as archive:
            info = tarfile.TarInfo(name="readme.txt")
            info.size = 4
            archive.addfile(info, io.BytesIO(b"data"))
        result = run(IDENTITY, "--image", str(path))
        self.assertNotEqual(result.returncode, 0)

    def test_a_blob_that_does_not_match_its_name_is_refused(self) -> None:
        import io
        import tarfile

        path = self.dir / "bad.tar"
        with tarfile.open(path, "w") as archive:
            info = tarfile.TarInfo(name=f"blobs/sha256/{'0' * 64}")
            info.size = 4
            archive.addfile(info, io.BytesIO(b"data"))
        result = run(IDENTITY, "--image", str(path))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match its content digest", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
