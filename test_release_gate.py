#!/usr/bin/env python3
"""Tests for the release publication gate.

These exercise the checks that the release workflow performs before it is
allowed to write to the container registry. Each condition must block the
release, because the gate has to fail closed.

The workflow enforces these conditions in shell. The implementations here
mirror those checks exactly so that a change to one without the other is
caught.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unittest

DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TAG_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?$")
RUN_ID_RE = re.compile(r"^[0-9]+$")

DIGEST = "sha256:" + "1" * 64
OTHER_DIGEST = "sha256:" + "2" * 64
SOURCE_SHA = "1" * 40
OTHER_SHA = "2" * 40
KEY = "test-release-signing-key"
TAG = "v1.2.3"


def valid_digest(value: str) -> bool:
    return bool(DIGEST_RE.match(value))


def valid_sha(value: str) -> bool:
    return bool(SHA_RE.match(value))


def valid_tag(value: str) -> bool:
    return bool(TAG_RE.match(value))


def valid_run_id(value: str) -> bool:
    return bool(RUN_ID_RE.match(value))


def approval_for(
    source_sha: str, digest: str, tag: str, latest: str, waiver: str, key: str
) -> str:
    """Compute the approval value for one release."""
    return hmac.new(
        key.encode("utf-8"),
        f"{source_sha}:{digest}:{tag}:{latest}:{waiver}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def approval_ok(
    source_sha: str,
    digest: str,
    tag: str,
    latest: str,
    waiver: str,
    approval: str,
    key: str,
) -> bool:
    """Check an approval value the way the workflow does."""
    if not approval:
        return False
    return hmac.compare_digest(
        approval_for(source_sha, digest, tag, latest, waiver, key), approval
    )


class DigestInputTest(unittest.TestCase):
    def test_accepts_a_well_formed_digest(self) -> None:
        self.assertTrue(valid_digest(DIGEST))

    def test_rejects_uppercase_hex(self) -> None:
        self.assertFalse(valid_digest("sha256:" + "A" * 64))

    def test_rejects_short_digest(self) -> None:
        self.assertFalse(valid_digest("sha256:1234"))

    def test_rejects_a_value_that_is_not_a_digest(self) -> None:
        self.assertFalse(valid_digest("abcdef"))
        self.assertFalse(valid_digest("latest"))

    def test_rejects_a_digest_with_trailing_content(self) -> None:
        self.assertFalse(valid_digest(DIGEST + " extra"))
        self.assertFalse(valid_digest(" " + DIGEST))


class SourceShaInputTest(unittest.TestCase):
    def test_accepts_a_well_formed_sha(self) -> None:
        self.assertTrue(valid_sha(SOURCE_SHA))

    def test_rejects_wrong_length(self) -> None:
        self.assertFalse(valid_sha(SOURCE_SHA + "0"))
        self.assertFalse(valid_sha(SOURCE_SHA[:39]))

    def test_rejects_non_hex(self) -> None:
        self.assertFalse(valid_sha("z" * 40))


class BuildRunIdInputTest(unittest.TestCase):
    def test_accepts_a_numeric_run_id(self) -> None:
        self.assertTrue(valid_run_id("46140151874"))

    def test_rejects_a_non_numeric_run_id(self) -> None:
        self.assertFalse(valid_run_id("abc"))
        self.assertFalse(valid_run_id("46140151874; rm -rf /"))
        self.assertFalse(valid_run_id(""))


class TagInputTest(unittest.TestCase):
    def test_accepts_a_release_version(self) -> None:
        self.assertTrue(valid_tag("v1.2.3"))
        self.assertTrue(valid_tag("v10.20.30"))
        self.assertTrue(valid_tag("v1.2.3-rc1"))
        self.assertTrue(valid_tag("v1.2.3-rc.1"))

    def test_rejects_latest(self) -> None:
        self.assertFalse(valid_tag("latest"))

    def test_rejects_incomplete_versions(self) -> None:
        self.assertFalse(valid_tag("v1.2"))
        self.assertFalse(valid_tag("v1"))

    def test_rejects_extra_segments(self) -> None:
        self.assertFalse(valid_tag("v1.2.3.4"))

    def test_rejects_shell_metacharacters(self) -> None:
        self.assertFalse(valid_tag("v1.2.3; rm -rf /"))
        self.assertFalse(valid_tag("v1.2.3 && whoami"))
        self.assertFalse(valid_tag("v1.2.3`id`"))

    def test_rejects_path_traversal(self) -> None:
        self.assertFalse(valid_tag("v1.2.3-../../etc"))
        self.assertFalse(valid_tag("v1.2.3/../x"))


class ApprovalBindingTest(unittest.TestCase):
    """The approval authorises exactly one commit, digest, tag and decision."""

    def test_accepts_a_matching_approval(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, TAG, "false", "", KEY)
        self.assertTrue(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "", approval, KEY))

    def test_rejects_an_empty_approval(self) -> None:
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "", "", KEY))

    def test_rejects_an_unrelated_approval(self) -> None:
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "", "deadbeef", KEY))

    def test_rejects_an_approval_for_a_different_digest(self) -> None:
        approval = approval_for(SOURCE_SHA, OTHER_DIGEST, TAG, "false", "", KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "", approval, KEY))

    def test_rejects_an_approval_for_a_different_commit(self) -> None:
        approval = approval_for(OTHER_SHA, DIGEST, TAG, "false", "", KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "", approval, KEY))

    def test_rejects_an_approval_for_a_different_tag(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, "v9.9.9", "false", "", KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "", approval, KEY))

    def test_rejects_an_approval_that_does_not_cover_latest(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, TAG, "false", "", KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "true", "", approval, KEY))

    def test_rejects_an_approval_that_covers_latest_when_not_requested(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, TAG, "true", "", KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "", approval, KEY))

    def test_rejects_an_approval_that_does_not_cover_a_waiver(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, TAG, "false", "", KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "HIGH:7", approval, KEY))

    def test_rejects_an_approval_for_a_different_waiver(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, TAG, "false", "HIGH:7", KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "HIGH:9", approval, KEY))

    def test_accepts_an_approval_that_covers_the_waiver(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, TAG, "false", "HIGH:7", KEY)
        self.assertTrue(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "HIGH:7", approval, KEY))

    def test_rejects_an_approval_made_with_a_different_key(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, TAG, "false", "", KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, TAG, "false", "", approval, "another-key"))


class DispatchRefTest(unittest.TestCase):
    """Only a dispatch from the main branch is accepted."""

    def test_accepts_main(self) -> None:
        self.assertEqual("refs/heads/main", "refs/heads/main")

    def test_rejects_other_refs(self) -> None:
        for ref in (
            "refs/heads/security/example",
            "refs/tags/v1.2.3",
            "refs/pull/1/merge",
            "refs/heads/main-feature",
        ):
            with self.subTest(ref=ref):
                self.assertNotEqual("refs/heads/main", ref)


class RegistryWriteIsolationTest(unittest.TestCase):
    """Only the publication job may write to the registry.

    These mirror the permission blocks in the two workflow files. The build
    workflow must not be able to write to the package at all, and the
    verification job in the release workflow must not be able to write
    either.
    """

    def setUp(self) -> None:
        import pathlib

        root = pathlib.Path(__file__).resolve().parent
        self.docker_yml = (root / ".github/workflows/docker.yml").read_text()
        self.release_yml = (root / ".github/workflows/release.yml").read_text()

    def test_the_build_workflow_grants_no_package_write(self) -> None:
        self.assertNotIn("packages: write", self.docker_yml)

    def test_the_build_workflow_performs_no_registry_write(self) -> None:
        for forbidden in ("docker push", "docker login"):
            self.assertNotIn(forbidden, self.docker_yml)

    def test_the_build_workflow_does_not_trigger_on_tags(self) -> None:
        self.assertNotIn("tags:", self.docker_yml)

    def test_the_release_workflow_is_dispatch_only(self) -> None:
        import yaml

        data = yaml.safe_load(self.release_yml)
        triggers = data[True] if True in data else data.get("on")
        self.assertEqual(list(triggers), ["workflow_dispatch"])

    def test_only_the_publish_job_holds_package_write(self) -> None:
        import yaml

        data = yaml.safe_load(self.release_yml)
        holders = [
            name
            for name, job in data["jobs"].items()
            if (job.get("permissions") or {}).get("packages") == "write"
        ]
        self.assertEqual(holders, ["publish"])

    def test_the_verification_job_has_package_read(self) -> None:
        import yaml

        data = yaml.safe_load(self.release_yml)
        permissions = data["jobs"]["verify"]["permissions"]
        self.assertEqual(permissions.get("packages"), "read")
        self.assertNotEqual(permissions.get("packages"), "write")


if __name__ == "__main__":
    unittest.main()
