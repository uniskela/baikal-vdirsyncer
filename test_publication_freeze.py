"""Assert validation stays read-only and release publication stays gated."""

from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent
WORKFLOWS = ROOT / ".github" / "workflows"
PUBLISH_ENABLED = ROOT / ".github" / "publish-enabled"


def _strip_yaml_comments(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


class PublicationFreezeTest(unittest.TestCase):
    def test_expected_workflows_exist(self):
        names = sorted(p.name for p in WORKFLOWS.glob("*.yml"))
        self.assertEqual(names, ["docker.yml", "release.yml"])

    def test_publication_gate_is_disabled(self):
        self.assertEqual(PUBLISH_ENABLED.read_text(encoding="utf-8").strip(), "false")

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
        self.assertGreaterEqual(len(declarations), 2)
        permission_keys = re.findall(
            r"(?m)^[ \t]+(actions|attestations|checks|contents|deployments|"
            r"id-token|issues|models|packages|pages|pull-requests|"
            r"repository-projects|security-events|statuses):\s*\S+",
            text,
        )
        self.assertEqual(set(permission_keys), {"contents"})
        self.assertNotIn("packages", permission_keys)

    def test_docker_workflow_has_no_registry_login_or_push(self):
        text = _strip_yaml_comments(
            (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
        ).lower()
        self.assertNotIn("docker login", text)
        self.assertNotIn("docker push", text)
        self.assertNotIn("ghcr_token", text)

    def test_docker_workflow_does_not_trigger_on_version_tags(self):
        text = _strip_yaml_comments((WORKFLOWS / "docker.yml").read_text(encoding="utf-8"))
        self.assertNotRegex(text, r"(?m)^\s*tags:\s*")
        self.assertNotIn("'v*'", text)
        self.assertNotIn('"v*"', text)
        self.assertNotIn("v[0-9]+.[0-9]+.[0-9]+", text)

    def test_docker_workflow_uploads_audit_reports_not_image_archives_by_default(self):
        text = (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
        self.assertIn("Upload image audit reports for manual review", text)
        self.assertNotIn("release-candidate-", text)
        self.assertIn("bridge-image.tar", text)
        self.assertIn('rm "$RUNNER_TEMP/bridge-image.tar"', text)
        self.assertIn("inputs.upload_image_archive", text)
        before_upload, upload = text.split(
            "Upload image audit reports for manual review", 1
        )
        self.assertNotIn("upload-artifact", before_upload.lower())
        self.assertIn("upload-artifact", upload.lower())
        self.assertIn("bridge-audit/", upload)
        self.assertNotIn("bridge-image.tar", upload.split("Preserve the tested image archive")[0])

    def test_release_workflow_is_tag_triggered_and_gated(self):
        text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        stripped = _strip_yaml_comments(text)
        self.assertIn('v[0-9]+.[0-9]+.[0-9]+', stripped)
        self.assertIn("publish-enabled", text)
        self.assertIn("needs.gate.outputs.enabled == 'true'", stripped)
        self.assertIn("Build and Publish Docker Image", text)
        self.assertIn("assemble-corresponding-source.sh", text)
        self.assertIn("generate-notes", text)
        self.assertIn("sbom.cdx.json", text)
        self.assertIn("packages: write", stripped)
        # packages:write only on the gated publish job, not workflow default.
        workflow_header = stripped.split("jobs:", 1)[0]
        self.assertIsNone(re.search(r"(?m)^\s*packages:\s*write\s*$", workflow_header))
        self.assertIn("contents: read", workflow_header)

    def test_release_reuses_validation_workflow(self):
        text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        self.assertIn("uses: ./.github/workflows/docker.yml", text)
        self.assertIn("upload_image_archive: true", text)

    def test_no_historical_publish_workflow_title_on_tip(self):
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(
                text.splitlines()[0],
                r"Build and Publish Docker Image",
            )


if __name__ == "__main__":
    unittest.main()
