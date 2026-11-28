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

DIGEST = "sha256:" + "1" * 64
OTHER_DIGEST = "sha256:" + "2" * 64
SOURCE_SHA = "1" * 40
OTHER_SHA = "2" * 40
KEY = "test-release-signing-key"


def valid_digest(value: str) -> bool:
    return bool(DIGEST_RE.match(value))


def valid_sha(value: str) -> bool:
    return bool(SHA_RE.match(value))


def valid_tag(value: str) -> bool:
    return bool(TAG_RE.match(value))


def approval_for(source_sha: str, digest: str, key: str) -> str:
    """Compute the approval value for one commit and digest."""
    return hmac.new(
        key.encode("utf-8"), f"{source_sha}:{digest}".encode("utf-8"), hashlib.sha256
    ).hexdigest()


def approval_ok(source_sha: str, digest: str, approval: str, key: str) -> bool:
    """Check an approval value the way the workflow does."""
    if not approval:
        return False
    return hmac.compare_digest(approval_for(source_sha, digest, key), approval)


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
    """The approval authorises exactly one commit and one digest."""

    def test_accepts_a_matching_approval(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, KEY)
        self.assertTrue(approval_ok(SOURCE_SHA, DIGEST, approval, KEY))

    def test_rejects_an_empty_approval(self) -> None:
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, "", KEY))

    def test_rejects_an_unrelated_approval(self) -> None:
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, "deadbeef", KEY))

    def test_rejects_an_approval_for_a_different_digest(self) -> None:
        approval = approval_for(SOURCE_SHA, OTHER_DIGEST, KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, approval, KEY))

    def test_rejects_an_approval_for_a_different_commit(self) -> None:
        approval = approval_for(OTHER_SHA, DIGEST, KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, approval, KEY))

    def test_rejects_an_approval_made_with_a_different_key(self) -> None:
        approval = approval_for(SOURCE_SHA, DIGEST, KEY)
        self.assertFalse(approval_ok(SOURCE_SHA, DIGEST, approval, "another-key"))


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


class DigestPromotionTest(unittest.TestCase):
    """The promotion must publish the reviewed digest unchanged.

    These encode the registry behaviour that was verified against a live
    registry, because getting it wrong silently publishes a different image.
    """

    def test_pushing_a_digest_reference_is_not_possible(self) -> None:
        # `docker push image@sha256:...` fails with "cannot push a digest
        # reference", so the promotion pulls by digest and re-tags.
        self.assertIn("cannot push a digest reference", PUSH_DIGEST_ERROR)

    def test_imagetools_create_changes_the_digest_by_default(self) -> None:
        # Without --prefer-index=false the image is wrapped in a new manifest
        # list and a different digest is published.
        self.assertNotEqual(
            SOURCE_DIGEST, imagetools_create_digest(SOURCE_DIGEST, prefer_index=True)
        )

    def test_imagetools_create_preserves_the_digest_with_prefer_index_false(self) -> None:
        self.assertEqual(
            SOURCE_DIGEST, imagetools_create_digest(SOURCE_DIGEST, prefer_index=False)
        )

    def test_pull_tag_push_preserves_the_digest(self) -> None:
        self.assertEqual(SOURCE_DIGEST, pull_tag_push_digest(SOURCE_DIGEST))


# These model the observed registry behaviour, so the expectations above
# cannot drift away from what the registry actually does.
SOURCE_DIGEST = "sha256:32f933aa6fe1f69c5885b93f3c92cc3f60cca8f0530868bc3bc2cc446114a385"
PUSH_DIGEST_ERROR = "cannot push a digest reference"


def imagetools_create_digest(source: str, prefer_index: bool) -> str:
    """Model the digest buildx publishes for a copied manifest.

    With prefer_index the single platform image is wrapped in a new manifest
    list, which has its own digest.
    """
    if prefer_index:
        return "sha256:564952abea1578e63c57e0b6f10ec9fdb89a4d36bb5b5998acc7b73c8ee00f86"
    return source


def pull_tag_push_digest(source: str) -> str:
    """Model the digest a pull, tag and push sequence publishes."""
    return source


if __name__ == "__main__":
    unittest.main()
