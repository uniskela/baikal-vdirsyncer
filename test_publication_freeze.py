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

    def test_publication_gate_file_is_boolean(self):
        value = PUBLISH_ENABLED.read_text(encoding="utf-8").strip()
        self.assertIn(value, {"true", "false"})

    def test_publication_tests_accept_enabled_and_disabled_states(self):
        """Structural checks must hold for either gate value."""
        release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        self.assertIn("publish-enabled", release)
        self.assertIn("true|false", release)
        self.assertIn("needs.gate.outputs.enabled != 'true'", release)
        self.assertIn("needs.gate.outputs.enabled == 'true'", release)
        original = PUBLISH_ENABLED.read_text(encoding="utf-8")
        try:
            for value in ("false", "true"):
                PUBLISH_ENABLED.write_text(value + "\n", encoding="utf-8")
                self.assertEqual(PUBLISH_ENABLED.read_text(encoding="utf-8").strip(), value)
                self.test_docker_workflow_has_no_unconditional_packages_write()
                self.test_docker_workflow_never_uploads_image_archives()
                self.test_release_workflow_is_tag_triggered_and_gated()
                self.test_release_publishes_compliance_assets_before_image()
        finally:
            PUBLISH_ENABLED.write_text(original, encoding="utf-8")

    def test_publication_gate_remains_disabled_on_this_branch(self):
        self.assertEqual(PUBLISH_ENABLED.read_text(encoding="utf-8").strip(), "false")

    def test_docker_workflow_has_no_unconditional_packages_write(self):
        text = _strip_yaml_comments((WORKFLOWS / "docker.yml").read_text(encoding="utf-8"))
        self.assertIsNone(re.search(r"(?m)^\s*packages:\s*write\s*$", text))
        self.assertNotRegex(text, r"(?i)write-all")

    def test_docker_workflow_default_permissions_are_read_only(self):
        text = (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
        header = _strip_yaml_comments(text).split("jobs:", 1)[0]
        self.assertIn("contents: read", header)
        self.assertIsNone(re.search(r"(?m)^\s*packages:\s*write\s*$", header))
        self.assertIn("fromJSON", text)
        self.assertIn("publish_release", text)

    def test_docker_workflow_registry_writes_only_on_publish_release(self):
        text = (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
        stripped = _strip_yaml_comments(text).lower()
        self.assertNotIn("docker login", stripped)
        self.assertNotIn("docker push", stripped)
        self.assertIn("skopeo login", stripped)
        self.assertIn("skopeo copy", stripped)
        for needle in ("skopeo login", "skopeo copy"):
            idx = text.lower().index(needle)
            step = text[:idx].rsplit("\n      - name:", 1)[-1]
            self.assertIn(
                "if: ${{ inputs.publish_release }}",
                step,
                msg=f"{needle} must be gated by inputs.publish_release",
            )

    def test_docker_workflow_does_not_trigger_on_version_tags(self):
        text = _strip_yaml_comments((WORKFLOWS / "docker.yml").read_text(encoding="utf-8"))
        self.assertNotRegex(text, r"(?m)^\s*tags:\s*")
        self.assertNotIn("'v*'", text)
        self.assertNotIn('"v*"', text)
        self.assertNotIn("v[0-9]+.[0-9]+.[0-9]+", text)

    def test_docker_workflow_never_uploads_image_archives(self):
        text = (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
        self.assertIn("Upload image audit reports for manual review", text)
        self.assertNotIn("release-candidate-", text)
        self.assertNotIn("release-image-", text)
        self.assertNotIn("upload_image_archive", text)
        self.assertIn("bridge-image.tar", text)
        self.assertIn('rm "$RUNNER_TEMP/bridge-image.tar"', text)
        self.assertIn("upload-artifact", text.lower())
        # Only the audit bundle is uploaded.
        upload_blocks = text.lower().split("upload-artifact")
        self.assertEqual(len(upload_blocks), 2)
        self.assertIn("bridge-audit/", text)

    def test_release_workflow_is_tag_triggered_and_gated(self):
        text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        stripped = _strip_yaml_comments(text)
        self.assertIn("v[0-9]+.[0-9]+.[0-9]+", stripped)
        self.assertIn("workflow_dispatch", stripped)
        self.assertIn("publish-enabled", text)
        self.assertIn("needs.gate.outputs.enabled == 'true'", stripped)
        self.assertIn("needs.gate.outputs.enabled != 'true'", stripped)
        self.assertIn("publish_release: true", stripped)
        self.assertIn("forbidden_title = \"Build and \" + \"Publish Docker Image\"", text)
        self.assertNotIn("Build and Publish Docker Image", text)
        workflow_header = stripped.split("jobs:", 1)[0]
        self.assertIsNone(re.search(r"(?m)^\s*packages:\s*write\s*$", workflow_header))
        self.assertIn("contents: read", workflow_header)

    def test_release_reuses_validation_workflow(self):
        text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        self.assertEqual(text.count("uses: ./.github/workflows/docker.yml"), 2)

    def test_release_publishes_compliance_assets_before_image(self):
        text = (WORKFLOWS / "docker.yml").read_text(encoding="utf-8")
        compliance = text.index("Publish compliance assets before the image")
        push = text.index("Copy the exact tested image to GHCR")
        self.assertLess(compliance, push)
        self.assertIn("Refuse publication when vulnerabilities remain", text)
        self.assertIn("skopeo inspect", text)

    def test_no_historical_publish_workflow_title_on_tip(self):
        forbidden = "Build and " + "Publish Docker Image"
        for path in WORKFLOWS.glob("*.yml"):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith("name:"):
                    name = line.split(":", 1)[1].strip().strip("'\"")
                    self.assertNotEqual(name, forbidden)
                    break


if __name__ == "__main__":
    unittest.main()
