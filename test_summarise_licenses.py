"""Tests for Trivy licence summarisation."""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


def _load_summarise():
    path = Path(__file__).resolve().parent / "scripts" / "summarise-licenses.py"
    spec = importlib.util.spec_from_file_location("summarise_licenses", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class SummariseLicensesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_summarise()

    def test_reads_trivy_license_class_results(self):
        findings = {
            "Results": [
                {
                    "Target": "OS Packages",
                    "Class": "license",
                    "Licenses": [
                        {"Name": "MIT", "PkgName": "foo"},
                        {"Name": "GPL-2.0-only", "PkgName": "bar"},
                        {"Name": "MIT", "PkgName": "baz"},
                    ],
                },
                {
                    "Target": "alpine",
                    "Class": "os-pkgs",
                    "Packages": [
                        {"Name": "musl", "Licenses": ["MIT"]},
                    ],
                    "Vulnerabilities": [],
                },
            ]
        }
        summary = self.mod.summarise(findings)
        self.assertEqual(summary["counts"]["MIT"], 2)
        self.assertEqual(summary["counts"]["GPL-2.0-only"], 1)
        self.assertEqual(summary["licenses"], ["GPL-2.0-only", "MIT"])

    def test_falls_back_to_package_licenses_when_needed(self):
        findings = {
            "Results": [
                {
                    "Target": "alpine",
                    "Class": "os-pkgs",
                    "Packages": [
                        {"Name": "musl", "Licenses": ["MIT"]},
                        {"Name": "busybox", "Licenses": ["GPL-2.0-only"]},
                    ],
                }
            ]
        }
        summary = self.mod.summarise(findings)
        self.assertEqual(summary["counts"]["MIT"], 1)
        self.assertEqual(summary["counts"]["GPL-2.0-only"], 1)

    def test_does_not_emit_only_unknown_for_real_package_licenses(self):
        # The defective extractor read Packages[].License (singular), which
        # Trivy does not populate, yielding only UNKNOWN.
        findings = {
            "Results": [
                {
                    "Class": "os-pkgs",
                    "Packages": [{"Name": "musl", "Licenses": ["MIT"]}],
                }
            ]
        }
        summary = self.mod.summarise(findings)
        self.assertNotEqual(summary["licenses"], ["UNKNOWN"])
        self.assertEqual(summary["licenses"], ["MIT"])

    def test_writes_output_file(self):
        findings = {
            "Results": [
                {
                    "Class": "license",
                    "Licenses": [{"Name": "Apache-2.0"}],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "findings.json"
            dst = Path(tmp) / "licenses.json"
            src.write_text(json.dumps(findings), encoding="utf-8")
            self.assertEqual(
                self.mod.main(["summarise-licenses.py", str(src), str(dst)]), 0
            )
            written = json.loads(dst.read_text(encoding="utf-8"))
            self.assertEqual(written["licenses"], ["Apache-2.0"])


if __name__ == "__main__":
    unittest.main()
