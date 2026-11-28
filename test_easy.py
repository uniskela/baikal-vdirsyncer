import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import easy

class AutomaticSetupTests(unittest.TestCase):
    def test_calendar_selection_is_explicit(self):
        base = {"ICLOUD_USERNAME": "example@example.invalid",
                "ICLOUD_APP_PASSWORD": "test-password"}
        for invalid in ("", "[]", "null", "true", '[""]', '"Personal"'):
            with self.subTest(invalid=invalid), patch.dict(os.environ, {**base, "ICLOUD_CALENDARS": invalid}, clear=True):
                with self.assertRaises(ValueError):
                    easy.settings()
        with patch.dict(os.environ, {**base, "ICLOUD_CALENDARS": '["Personal"]'}, clear=True):
            self.assertEqual(easy.settings()[2], ["Personal"])
        with patch.dict(os.environ, {**base, "ICLOUD_CALENDARS": "all"}, clear=True):
            self.assertIsNone(easy.settings()[2])

    def test_collection_origin_validation(self):
        for url in ("https://caldav.icloud.com/calendar/", "https://p01-caldav.icloud.com/calendar/"):
            self.assertTrue(easy.apple_collection_url(url))
        for url in ("http://caldav.icloud.com/", "https://icloud.com.example.org/",
                    "https://example.org/icloud.com", "https://user:pass@icloud.com/"):
            self.assertFalse(easy.apple_collection_url(url))

    def test_alias_is_stable_and_path_safe(self):
        alias = easy.alias_for("../../private calendar")
        self.assertRegex(alias, r"^calendar-[0-9a-f]{24}$")
        self.assertEqual(alias, easy.alias_for("../../private calendar"))
        self.assertNotEqual(alias, easy.alias_for("different"))

    def test_generated_secrets_survive_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secret"
            first = easy.get_or_create(path)
            self.assertRegex(first, r"^[A-Za-z0-9_-]{43}$")
            self.assertEqual(first, easy.get_or_create(path))
            self.assertEqual(path.read_text().strip(), first)
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

if __name__ == "__main__":
    unittest.main()
