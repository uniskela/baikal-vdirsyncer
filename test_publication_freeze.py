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
        self.assertEqual(
            names,
            ["ci-image-publish.yml", "ci-image.yml", "docker.yml", "release.yml"],
        )

    def test_publication_gate_file_is_boolean(self):
        value = PUBLISH_ENABLED.read_text(encoding="utf-8").strip()
        self.assertIn(value, {"true", "false"})

    def test_publication_tests_accept_enabled_and_disabled_states(self):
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
                self.test_docker_entrypoint_is_read_only()
                self.test_ci_image_never_uploads_image_archives()
                self.test_release_workflow_is_tag_triggered_and_gated()
                self.test_release_publishes_compliance_assets_before_image()
        finally:
            PUBLISH_ENABLED.write_text(original, encoding="utf-8")

    def test_publication_gate_is_enabled_for_release_activation(self):
        # This branch intentionally activates publication for v0.1.1.
        self.assertEqual(PUBLISH_ENABLED.read_text(encoding="utf-8").strip(), "true")

    def test_docker_entrypoint_is_read_only(self):
        text = _strip_yaml_comments((WORKFLOWS / "docker.yml").read_text(encoding="utf-8"))
        self.assertIsNone(re.search(r"(?m)^\s*packages:\s*write\s*$", text))
        self.assertNotIn("docker login", text.lower())
        self.assertNotIn("skopeo", text.lower())
        self.assertNotIn("inputs.", text)
        self.assertIn("uses: ./.github/workflows/ci-image.yml", text)

    def test_docker_entrypoint_does_not_trigger_on_version_tags(self):
        text = _strip_yaml_comments((WORKFLOWS / "docker.yml").read_text(encoding="utf-8"))
        self.assertNotRegex(text, r"(?m)^\s*tags:\s*")
        self.assertNotIn("v[0-9]+.[0-9]+.[0-9]+", text)

    def test_ci_image_is_workflow_call_only(self):
        for name in ("ci-image.yml", "ci-image-publish.yml"):
            text = _strip_yaml_comments((WORKFLOWS / name).read_text(encoding="utf-8"))
            self.assertIn("workflow_call:", text)
            self.assertNotIn("pull_request:", text)
            self.assertNotIn("workflow_dispatch:", text)

    def test_ci_image_never_uploads_image_archives(self):
        for name in ("ci-image.yml", "ci-image-publish.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertIn("Upload image audit reports for manual review", text)
            self.assertNotIn("release-candidate-", text)
            self.assertNotIn("release-image-", text)
            self.assertIn("bridge-image.tar", text)
            self.assertIn('rm "$RUNNER_TEMP/bridge-image.tar"', text)
            self.assertEqual(text.lower().count("upload-artifact"), 1)

    def test_validate_path_has_no_publish_steps(self):
        text = (WORKFLOWS / "ci-image.yml").read_text(encoding="utf-8")
        self.assertNotIn("skopeo", text.lower())
        self.assertNotIn("publish_release", text)
        self.assertNotIn("gh release create", text)
        self.assertIsNone(re.search(r"(?m)^\s*packages:\s*write\s*$", text))

    def test_publish_path_registry_writes_are_gated(self):
        text = (WORKFLOWS / "ci-image-publish.yml").read_text(encoding="utf-8")
        self.assertIn("skopeo login", text.lower())
        self.assertIn("skopeo copy", text.lower())
        self.assertIn("docker push", text.lower())
        self.assertNotRegex(text, r"docker-daemon:")
        self.assertNotIn("containers/storage", text.lower())
        self.assertRegex(text, r"(?m)^\s*packages:\s*write\s*$")
        for needle in ("skopeo login", "skopeo copy", "docker push"):
            idx = text.lower().index(needle)
            step = text[:idx].rsplit("\n      - name:", 1)[-1]
            self.assertIn("if: ${{ inputs.publish_release }}", step)

    def test_publish_uses_config_digest_and_registry_promotion(self):
        text = (WORKFLOWS / "ci-image-publish.yml").read_text(encoding="utf-8")
        self.assertIn("Record tested image config digest", text)
        self.assertIn("config_digest", text)
        self.assertIn("config-digest.txt", text)
        self.assertIn('skopeo copy "docker://$IMAGE@$digest"', text)
        self.assertIn("gh release upload", text)
        self.assertIn("--clobber", text)
        self.assertIn("remote_config_from_ref", text)

    def test_publish_job_uses_release_environment(self):
        publish = _strip_yaml_comments(
            (WORKFLOWS / "ci-image-publish.yml").read_text(encoding="utf-8")
        )
        release = _strip_yaml_comments(
            (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        )
        self.assertIn("environment: release", publish)
        self.assertNotIn("environment: release", release)

    def test_release_workflow_is_tag_triggered_and_gated(self):
        text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        stripped = _strip_yaml_comments(text)
        self.assertIn("v[0-9]+.[0-9]+.[0-9]+", stripped)
        self.assertIn("workflow_dispatch", stripped)
        self.assertIn("publish-enabled", text)
        self.assertIn("ci-image.yml", text)
        self.assertIn("ci-image-publish.yml", text)
        self.assertIn("merge-base --is-ancestor", text)
        self.assertNotIn("environment: release", stripped)
        self.assertIn('forbidden_title = "Build and " + "Publish Docker Image"', text)
        self.assertNotIn("Build and Publish Docker Image", text)
        workflow_header = stripped.split("jobs:", 1)[0]
        self.assertIsNone(re.search(r"(?m)^\s*packages:\s*write\s*$", workflow_header))

    def test_release_reuses_image_workflows(self):
        text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        self.assertIn("uses: ./.github/workflows/ci-image.yml", text)
        self.assertIn("uses: ./.github/workflows/ci-image-publish.yml", text)

    def test_release_publishes_compliance_assets_before_image(self):
        text = (WORKFLOWS / "ci-image-publish.yml").read_text(encoding="utf-8")
        compliance = text.index("Publish compliance assets before the image")
        push = text.index("Promote the exact tested image to GHCR")
        self.assertLess(compliance, push)
        self.assertIn("Refuse publication when vulnerabilities remain", text)
        self.assertIn("skopeo inspect", text)
        self.assertIn(".config.digest", text)

    def test_notices_and_assembler_cover_aiostream_and_apk_commits(self):
        notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        assembler = (ROOT / "scripts" / "assemble-corresponding-source.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("aiostream", notices)
        self.assertIn("GPL-3.0-or-later", notices)
        self.assertIn("aiostream-0.7.2-py3-none-any.whl", assembler)
        self.assertIn('pkg.get("c"', assembler)
        self.assertIn("*::http://*", assembler)
        self.assertIn("SUM_BY_FILE", assembler)
        self.assertIn("missing local source file", assembler)
        rehearse = (ROOT / "scripts" / "rehearse-publication.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("registry:2", rehearse)
        self.assertIn("127.0.0.1", rehearse)
        self.assertNotIn("ghcr.io", rehearse.split("SKOPEO_IMAGE", 1)[0])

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
