"""Assert validation workflows cannot publish to GHCR."""

from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent
WORKFLOWS = ROOT / ".github" / "workflows"


def _strip_yaml_comments(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


class PublicationFreezeTest(unittest.TestCase):
    def test_only_docker_workflow_exists(self):
        names = sorted(p.name for p in WORKFLOWS.glob("*.yml"))
        self.assertEqual(names, ["docker.yml"])

    def test_docker_workflow_has_no_packages_write(self):
        text = _strip_yaml_comments((WORKFLOWS / "docker.yml").read_text(encoding="utf-8"))
        self.assertIsNone(re.search(r"(?m)^\s*packages:\s*write\s*$", text))
        self.assertNotRegex(text, r"(?i)write-all")

    def test_docker_workflow_permissions_are_contents_read_only(self):
        text = (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
        declarations = re.findall(
            r"(?m)^[ \t]*permissions:\n([ \t]+)contents:\s*read\s*$",
            text,
        )
        self.assertEqual(len(declarations), 2)
        # No other permission keys anywhere in the workflow.
        permission_keys = re.findall(
            r"(?m)^[ \t]+(actions|attestations|checks|contents|deployments|"
            r"id-token|issues|models|packages|pages|pull-requests|"
            r"repository-projects|security-events|statuses):\s*\S+",
            text,
        )
        self.assertEqual(permission_keys, ["contents", "contents"])

    def test_docker_workflow_has_no_registry_login_or_push(self):
        text = _strip_yaml_comments(
            (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
        ).lower()
        self.assertNotIn("docker login", text)
        self.assertNotIn("docker push", text)
        self.assertNotIn("ghcr_token", text)

    def test_docker_workflow_does_not_trigger_on_version_tags(self):
        text = _strip_yaml_comments((WORKFLOWS / "docker.yml").read_text(encoding="utf-8"))
        self.assertNotRegex(text, r"(?m)^\s*tags:\s*\[")
        self.assertNotIn("'v*'", text)
        self.assertNotIn('"v*"', text)

    def test_docker_workflow_uploads_audit_reports_not_image_archives(self):
        text = (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
        self.assertIn("Upload image audit reports for manual review", text)
        self.assertNotIn("release-candidate-", text)
        # Temporary save for Trivy input is deleted in-job; no durable archive upload.
        self.assertIn("bridge-image.tar", text)
        self.assertIn('rm "$RUNNER_TEMP/bridge-image.tar"', text)
        before_upload, upload = text.split(
            "Upload image audit reports for manual review", 1
        )
        self.assertIn("upload-artifact", upload.lower())
        self.assertNotIn("upload-artifact", before_upload.lower())
        self.assertIn("bridge-audit/", upload)
        self.assertNotIn("bridge-image.tar", upload)
        self.assertNotIn("bridge-candidate/", upload)
        self.assertNotIn("bridge-release/", upload)

    def test_no_release_workflow_present(self):
        self.assertFalse((WORKFLOWS / "release.yml").exists())


if __name__ == "__main__":
    unittest.main()
