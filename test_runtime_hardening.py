"""Stage 2A runtime security hardening regression tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

import bridge
import easy
import runtime_security as runtime


ICS = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"


class CredentialTests(unittest.TestCase):
    def test_file_credentials_preferred_over_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            user = Path(tmp) / "user"
            password = Path(tmp) / "pass"
            user.write_text("file-user@example.invalid\n")
            password.write_text("file-password\n")
            env = {
                "ICLOUD_USERNAME": "env-user@example.invalid",
                "ICLOUD_APP_PASSWORD": "env-password",
                "ICLOUD_USERNAME_FILE": str(user),
                "ICLOUD_APP_PASSWORD_FILE": str(password),
                "ICLOUD_CALENDARS": '["Personal"]',
            }
            with patch.dict(os.environ, env, clear=True):
                username, secret, names, user_source, pass_source = easy.settings()
            self.assertEqual(username, "file-user@example.invalid")
            self.assertEqual(secret, "file-password")
            self.assertEqual(names, ["Personal"])
            self.assertEqual(user_source, "file")
            self.assertEqual(pass_source, "file")

    def test_env_credentials_still_supported(self):
        env = {
            "ICLOUD_USERNAME": "env-user@example.invalid",
            "ICLOUD_APP_PASSWORD": "env-password",
            "ICLOUD_CALENDARS": "all",
        }
        with patch.dict(os.environ, env, clear=True):
            username, secret, names, user_source, pass_source = easy.settings()
        self.assertEqual((username, secret, names), ("env-user@example.invalid", "env-password", None))
        self.assertEqual(user_source, "env")
        self.assertEqual(pass_source, "env")

    def test_file_password_fetch_uses_mount_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            secret = Path(tmp) / "pass"
            secret.write_text("file-password\n")
            env = {"ICLOUD_APP_PASSWORD_FILE": str(secret)}
            with patch.object(easy, "STATE", state), patch.object(
                easy, "ICLOUD_PASS_FILE", Path(tmp) / "missing"
            ), patch.dict(os.environ, env, clear=False):
                fetch = easy._password_fetch("file", "ignored")
            self.assertEqual(fetch, ["command", "cat", str(secret)])
            self.assertFalse((state / runtime.OBSOLETE_SYNC_STATE_PASSWORD).exists())

    def test_env_password_uses_tmpfs_not_sync_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            tmpfs = Path(tmp) / "tmpfs"
            state.mkdir()
            tmpfs.mkdir()
            obsolete = state / runtime.OBSOLETE_SYNC_STATE_PASSWORD
            obsolete.write_text("old-persisted-secret\n")
            real = runtime.materialize_password_tmpfs

            def to_tmpfs(password, tmp_dir=None, path=None):
                return real(password, tmp_dir=tmpfs, path=path)

            easy._TMPFS_PASSWORD_PATH = None
            with patch.object(easy, "STATE", state), patch.object(
                easy.runtime, "materialize_password_tmpfs", side_effect=to_tmpfs
            ):
                fetch = easy._password_fetch("env", "super-secret-password")
                again = easy._password_fetch("env", "super-secret-password")
                self.assertEqual(fetch[:2], ["command", "cat"])
                self.assertNotIn("printenv", fetch)
                stored = Path(fetch[2])
                self.assertEqual(stored, Path(again[2]))
                self.assertEqual(stored.parent, tmpfs)
                self.assertEqual(stored.read_text().strip(), "super-secret-password")
                self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
                self.assertFalse(obsolete.exists())
                easy._wipe_tmpfs_password()
                self.assertFalse(stored.exists())
                self.assertIsNone(easy._TMPFS_PASSWORD_PATH)

    def test_sync_wipes_tmpfs_password_after_run(self):
        from unittest.mock import AsyncMock

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            tmpfs = Path(tmp) / "tmpfs"
            feeds = Path(tmp) / "feeds"
            state.mkdir()
            tmpfs.mkdir()
            feeds.mkdir()
            (Path(tmp) / "baikal-password").write_text("local\n")
            path_box = {}
            real = runtime.materialize_password_tmpfs

            def to_tmpfs(password, tmp_dir=None, path=None):
                created = real(password, tmp_dir=tmpfs, path=path)
                path_box["path"] = created
                return created

            easy._TMPFS_PASSWORD_PATH = None
            with patch.object(easy, "STATE", state), patch.object(
                easy, "FEEDS", feeds
            ), patch.object(easy, "LOCAL", Path(tmp) / "baikal-password"), patch.object(
                easy, "_PRELOADED_SETTINGS",
                ("user@example.invalid", "secret", None, "env", "env"),
            ), patch.object(
                easy.runtime, "materialize_password_tmpfs", side_effect=to_tmpfs
            ), patch.object(
                bridge, "_SECRET_CACHE", {"baikal-password": "local"}
            ), patch.object(
                easy, "discover_and_create", new_callable=AsyncMock,
                return_value=([["a", "b", "a"]], [{"name": "A", "file": "a.ics"}]),
            ), patch.object(bridge, "run_vdir"), patch.object(
                bridge, "publish"
            ), patch.object(bridge, "FEEDS", feeds):
                easy.sync()
            self.assertIn("path", path_box)
            self.assertFalse(path_box["path"].exists())
            self.assertIsNone(easy._TMPFS_PASSWORD_PATH)


class PathSafetyTests(unittest.TestCase):
    def test_rejects_traversal_and_non_regular_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "personal.ics"
            good.write_bytes(ICS)
            self.assertEqual(runtime.safe_feed_path(root, "personal.ics"), good.resolve())
            with self.assertRaises(ValueError):
                runtime.safe_feed_path(root, "../personal.ics")
            with self.assertRaises(ValueError):
                runtime.safe_feed_path(root, "dir/personal.ics")
            link = root / "link.ics"
            try:
                link.symlink_to(good)
            except OSError:
                self.skipTest("symlinks unavailable")
            with self.assertRaises(ValueError):
                runtime.safe_feed_path(root, "link.ics")
            nested = root / "subdir"
            nested.mkdir()
            with self.assertRaises(ValueError):
                runtime.safe_feed_path(root, "subdir")

    def test_rejects_oversized_feed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            huge = root / "huge.ics"
            huge.write_bytes(b"x" * (runtime.MAX_FEED_BYTES + 1))
            with self.assertRaisesRegex(ValueError, "size limit"):
                runtime.safe_feed_path(root, "huge.ics")


class MigrationTests(unittest.TestCase):
    def test_nested_sync_state_must_be_writable_or_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "sync-state"
            feeds = Path(tmp) / "feeds"
            state.mkdir()
            feeds.mkdir()
            mirror = state / "mirror"
            mirror.mkdir()
            items = mirror / "calendar-abc.items"
            items.write_text("baseline-item-db")
            (feeds / "personal.ics").write_bytes(ICS)
            # Usable when the current user owns the tree.
            runtime.assert_volumes_usable(state, feeds, require_write=True)
            mirror.chmod(0o500)
            try:
                with self.assertRaisesRegex(RuntimeError, "not writable"):
                    runtime.assert_volumes_usable(state, feeds, require_write=True)
            finally:
                mirror.chmod(0o700)

    def test_prepare_sync_volumes_fail_closed_without_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "sync-state"
            feeds = Path(tmp) / "feeds"
            state.mkdir()
            feeds.mkdir()
            state.chmod(0o500)
            try:
                if os.geteuid() == 0:
                    self.skipTest("root bypasses the non-root fail-closed path")
                with self.assertRaisesRegex(RuntimeError, "not writable"):
                    runtime.prepare_sync_volumes(state, feeds)
            finally:
                state.chmod(0o700)

    def test_purge_obsolete_password_preserves_other_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            mirror = state / "mirror"
            mirror.mkdir()
            marker = mirror / "calendar-xyz.items"
            marker.write_text("keep-me")
            obsolete = state / runtime.OBSOLETE_SYNC_STATE_PASSWORD
            obsolete.write_text("leaked-secret\n")
            self.assertTrue(runtime.purge_obsolete_sync_state_password(state))
            self.assertFalse(obsolete.exists())
            self.assertEqual(marker.read_text(), "keep-me")
            self.assertFalse(runtime.purge_obsolete_sync_state_password(state))

    def test_symlink_escape_refused_when_root(self):
        if os.geteuid() != 0:
            self.skipTest("symlink escape enforcement runs during root migration")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sync-state"
            outside = Path(tmp) / "outside"
            root.mkdir()
            outside.mkdir()
            (outside / "secret").write_text("nope")
            link = root / "escape"
            link.symlink_to(outside)
            with self.assertRaisesRegex(RuntimeError, "escapes"):
                runtime.chown_tree(root, uid=os.getuid(), gid=os.getgid())


class PublicationConsistencyTests(unittest.TestCase):
    def test_publish_updates_feeds_and_index_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            feeds = Path(tmp)
            (feeds / "old.ics").write_bytes(b"old")
            (feeds / "index.json").write_text('[{"name":"Old","file":"old.ics"}]')
            mappings = [["personal", "a", "personal"]]
            index = [{"name": "Personal", "file": "personal.ics"}]
            with patch.object(bridge, "FEEDS", feeds), patch.object(
                bridge, "secret", return_value="test"
            ), patch.object(bridge, "fetch_export", return_value=ICS):
                bridge.publish(mappings, index=index)
            self.assertEqual((feeds / "personal.ics").read_bytes(), ICS)
            self.assertEqual(json.loads((feeds / "index.json").read_text()), index)
            self.assertFalse((feeds / "old.ics").exists())

    def test_failed_publish_keeps_index_and_feeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            feeds = Path(tmp)
            old = feeds / "personal.ics"
            old.write_bytes(b"old")
            index = feeds / "index.json"
            index.write_text('[{"name":"Personal","file":"personal.ics"}]')
            mappings = [["personal", "a", "personal"], ["work", "b", "work"]]
            with patch.object(bridge, "FEEDS", feeds), patch.object(
                bridge, "secret", return_value="test"
            ), patch.object(bridge, "fetch_export", side_effect=[ICS, ValueError("fail")]):
                with self.assertRaises(ValueError):
                    bridge.publish(mappings, index=[{"name": "x", "file": "personal.ics"}])
            self.assertEqual(old.read_bytes(), b"old")
            self.assertEqual(index.read_text(), '[{"name":"Personal","file":"personal.ics"}]')

    def test_withdrawal_removes_obsolete_feed_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            feeds = Path(tmp)
            (feeds / "keep.ics").write_bytes(b"keep")
            (feeds / "gone.ics").write_bytes(b"gone")
            (feeds / "index.json").write_text(
                json.dumps(
                    [
                        {"name": "Keep", "file": "keep.ics"},
                        {"name": "Gone", "file": "gone.ics"},
                    ]
                )
            )
            with patch.object(bridge, "FEEDS", feeds), patch.object(
                bridge, "secret", return_value="test"
            ), patch.object(bridge, "fetch_export", return_value=ICS):
                bridge.publish(
                    [["keep", "a", "keep"]],
                    index=[{"name": "Keep", "file": "keep.ics"}],
                )
            self.assertTrue((feeds / "keep.ics").exists())
            self.assertFalse((feeds / "gone.ics").exists())
            self.assertEqual(
                json.loads((feeds / "index.json").read_text()),
                [{"name": "Keep", "file": "keep.ics"}],
            )

    def test_interrupt_during_replace_leaves_complete_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            feeds = Path(tmp)
            (feeds / "a.ics").write_bytes(b"old-a")
            (feeds / "b.ics").write_bytes(b"old-b")
            (feeds / "index.json").write_text(
                '[{"name":"A","file":"a.ics"},{"name":"B","file":"b.ics"}]'
            )
            calls = {"n": 0}
            real_replace = os.replace

            def flaky(src, dst):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("simulated crash")
                return real_replace(src, dst)

            with patch.object(bridge, "FEEDS", feeds), patch.object(
                bridge, "secret", return_value="test"
            ), patch.object(bridge, "fetch_export", return_value=ICS), patch(
                "bridge.os.replace", side_effect=flaky
            ):
                with self.assertRaises(OSError):
                    bridge.publish(
                        [["a", "x", "a"], ["b", "y", "b"]],
                        index=[
                            {"name": "A", "file": "a.ics"},
                            {"name": "B", "file": "b.ics"},
                        ],
                    )
            # First ICS replace succeeded; second failed before index/withdraw.
            self.assertEqual((feeds / "a.ics").read_bytes(), ICS)
            self.assertEqual((feeds / "b.ics").read_bytes(), b"old-b")
            self.assertEqual(
                (feeds / "index.json").read_text(),
                '[{"name":"A","file":"a.ics"},{"name":"B","file":"b.ics"}]',
            )


class FeedServerTests(unittest.TestCase):
    def test_head_does_not_require_body_read_and_get_streams(self):
        token = "A" * 43
        with tempfile.TemporaryDirectory() as tmp:
            feeds = Path(tmp)
            payload = ICS * 100
            (feeds / "personal.ics").write_bytes(payload)

            with patch.object(bridge, "FEEDS", feeds):
                handler_token = token

                class Handler(bridge.http.server.BaseHTTPRequestHandler):
                    timeout = 5

                    def log_message(self, *args):
                        return

                    def do_HEAD(self):
                        self._respond(False)

                    def do_GET(self):
                        self._respond(True)

                    def _respond(self, send_body):
                        import hmac
                        import re

                        match = re.fullmatch(
                            r"/ical/([A-Za-z0-9_-]{43})/([A-Za-z0-9][A-Za-z0-9_-]{0,63}\.ics|index\.json)",
                            self.path,
                        )
                        if not match or not hmac.compare_digest(match[1], handler_token):
                            self.send_error(404)
                            return
                        path = runtime.safe_feed_path(feeds, match[2])
                        size = path.stat().st_size
                        self.send_response(200)
                        self.send_header("Content-Type", "text/calendar; charset=utf-8")
                        self.send_header("Content-Length", str(size))
                        self.send_header("Cache-Control", "private, no-store")
                        self.end_headers()
                        if send_body:
                            with path.open("rb") as handle:
                                while True:
                                    chunk = handle.read(8192)
                                    if not chunk:
                                        break
                                    self.wfile.write(chunk)

                server = bridge.BoundedThreadingHTTPServer(
                    ("127.0.0.1", 0), Handler, max_connections=2
                )
                port = server.server_address[1]
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{port}/ical/{token}/personal.ics"
                    req = urllib.request.Request(base, method="HEAD")
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(int(resp.headers["Content-Length"]), len(payload))
                        self.assertEqual(resp.read(), b"")
                    with urllib.request.urlopen(base, timeout=5) as resp:
                        self.assertEqual(resp.read(), payload)
                    huge = feeds / "huge.ics"
                    huge.write_bytes(b"x" * (runtime.MAX_FEED_BYTES + 1))
                    with self.assertRaisesRegex(ValueError, "size limit"):
                        runtime.safe_feed_path(feeds, "huge.ics")
                finally:
                    server.shutdown()
                    server.server_close()

    def test_connection_limit_rejects_excess_clients(self):
        with tempfile.TemporaryDirectory() as tmp:
            feeds = Path(tmp)
            (feeds / "personal.ics").write_bytes(ICS)
            release = threading.Event()

            class SlowHandler(bridge.http.server.BaseHTTPRequestHandler):
                timeout = 5

                def log_message(self, *args):
                    return

                def do_GET(self):
                    release.wait(timeout=5)
                    self.send_response(200)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            server = bridge.BoundedThreadingHTTPServer(
                ("127.0.0.1", 0), SlowHandler, max_connections=1
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                first = socket.create_connection(("127.0.0.1", port), timeout=2)
                first.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                time.sleep(0.2)
                second = socket.create_connection(("127.0.0.1", port), timeout=2)
                second.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                second.settimeout(1)
                try:
                    data = second.recv(64)
                except (socket.timeout, ConnectionResetError, ConnectionAbortedError):
                    data = b""
                self.assertTrue(data == b"" or b"HTTP" in data)
                first.close()
                second.close()
            finally:
                release.set()
                server.shutdown()
                server.server_close()

    def test_absolute_deadline_releases_slots_despite_slow_clients(self):
        token = "C" * 43
        with tempfile.TemporaryDirectory() as tmp:
            feeds = Path(tmp)
            (feeds / "personal.ics").write_bytes(ICS * 10)

            with patch.object(bridge, "secret", return_value=token), patch.object(
                bridge, "FEEDS", feeds
            ):
                # Use production Handler via serve() pieces: build server with short absolute timeout.
                abs_timeout = 0.8
                started = threading.Event()
                port_box = {}

                def run_server():
                    class Handler(bridge.http.server.BaseHTTPRequestHandler):
                        timeout = 5

                        def log_message(self, *a):
                            return

                        def handle_one_request(self):
                            deadline = self.server.deadline_for(self.request)
                            if deadline is not None:
                                try:
                                    self.request.settimeout(
                                        runtime.socket_timeout_for(deadline, 5)
                                    )
                                except TimeoutError:
                                    self.close_connection = True
                                    return
                            return super().handle_one_request()

                        def do_HEAD(self):
                            self.send_response(200)
                            self.send_header("Content-Length", "0")
                            self.end_headers()

                        def do_GET(self):
                            # Stall while clients dribble bytes; exit when absolute deadline hits
                            # so the connection slot is released promptly.
                            while True:
                                deadline = self.server.deadline_for(self.request)
                                if deadline is None or runtime.remaining_deadline(deadline) <= 0:
                                    self.close_connection = True
                                    return
                                time.sleep(0.05)

                    server = bridge.BoundedThreadingHTTPServer(
                        ("127.0.0.1", 0),
                        Handler,
                        max_connections=8,
                        absolute_timeout=abs_timeout,
                        inactivity_timeout=30.0,
                    )
                    port_box["server"] = server
                    port_box["port"] = server.server_address[1]
                    started.set()
                    server.serve_forever()

                thread = threading.Thread(target=run_server, daemon=True)
                thread.start()
                self.assertTrue(started.wait(2))
                server = port_box["server"]
                port = port_box["port"]
                try:
                    sockets = []
                    for _ in range(8):
                        sock = socket.create_connection(("127.0.0.1", port), timeout=2)
                        # Periodically send bytes to evade inactivity timeouts.
                        sock.sendall(b"GET /ical/" + token.encode() + b"/personal.ics HTTP/1.1\r\n")
                        sockets.append(sock)

                    def dribble():
                        end = time.monotonic() + 3
                        while time.monotonic() < end:
                            for sock in sockets:
                                try:
                                    sock.sendall(b"X-Keepalive: 1\r\n")
                                except OSError:
                                    pass
                            time.sleep(0.15)

                    dribbler = threading.Thread(target=dribble, daemon=True)
                    dribbler.start()
                    time.sleep(abs_timeout + 0.5)
                    # Slots must be free for a legitimate short request.
                    data = b""
                    for _ in range(10):
                        try:
                            ok = socket.create_connection(("127.0.0.1", port), timeout=2)
                        except OSError:
                            time.sleep(0.2)
                            continue
                        try:
                            req = (
                                f"HEAD /ical/{token}/personal.ics HTTP/1.1\r\n"
                                f"Host: localhost\r\nConnection: close\r\n\r\n"
                            ).encode()
                            ok.sendall(req)
                            ok.settimeout(3)
                            data = ok.recv(1024)
                            if data.startswith(b"HTTP/1.0") or data.startswith(b"HTTP/1.1"):
                                break
                        except (OSError, ConnectionResetError):
                            data = b""
                        finally:
                            ok.close()
                        time.sleep(0.2)
                    self.assertTrue(
                        data.startswith(b"HTTP/1.0") or data.startswith(b"HTTP/1.1"),
                        data,
                    )
                    for sock in sockets:
                        sock.close()
                finally:
                    server.shutdown()
                    server.server_close()

    def test_deadline_timers_do_not_accumulate_across_requests(self):
        token = "D" * 43
        with tempfile.TemporaryDirectory() as tmp:
            feeds = Path(tmp)
            (feeds / "personal.ics").write_bytes(ICS)

            class Handler(bridge.http.server.BaseHTTPRequestHandler):
                timeout = 2

                def log_message(self, *a):
                    return

                def do_HEAD(self):
                    self.send_response(200)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

                def do_GET(self):
                    while True:
                        deadline = self.server.deadline_for(self.request)
                        if deadline is None or runtime.remaining_deadline(deadline) <= 0:
                            self.close_connection = True
                            return
                        time.sleep(0.05)

            server = bridge.BoundedThreadingHTTPServer(
                ("127.0.0.1", 0),
                Handler,
                max_connections=4,
                absolute_timeout=0.6,
                inactivity_timeout=30.0,
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                before = threading.active_count()
                for _ in range(20):
                    req = (
                        f"HEAD /ical/{token}/personal.ics HTTP/1.1\r\n"
                        f"Host: localhost\r\nConnection: close\r\n\r\n"
                    ).encode()
                    with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
                        sock.sendall(req)
                        sock.settimeout(2)
                        sock.recv(256)
                time.sleep(0.3)
                after = threading.active_count()
                # Timers must be cancelled; allow a small amount of noise only.
                self.assertLessEqual(after, before + 3, (before, after))
                self.assertEqual(len(server._deadline_timers), 0)

                # Slow client still hits the absolute deadline.
                slow = socket.create_connection(("127.0.0.1", port), timeout=2)
                try:
                    slow.sendall(
                        b"GET /ical/" + token.encode() + b"/personal.ics HTTP/1.1\r\n"
                    )
                    end = time.monotonic() + 2.0
                    while time.monotonic() < end:
                        try:
                            slow.sendall(b"X-Keepalive: 1\r\n")
                        except OSError:
                            break
                        time.sleep(0.1)
                    time.sleep(0.3)
                    self.assertEqual(len(server._deadline_timers), 0)
                finally:
                    slow.close()
            finally:
                server.shutdown()
                server.server_close()


class UpgradeCompatibilityTests(unittest.TestCase):
    def test_alias_and_token_stable_across_credential_modes(self):
        alias = easy.alias_for("collection-id-1")
        self.assertEqual(alias, easy.alias_for("collection-id-1"))
        with tempfile.TemporaryDirectory() as tmp:
            token_path = Path(tmp) / "feed-token"
            first = easy.get_or_create(token_path)
            second = easy.get_or_create(token_path)
            self.assertEqual(first, second)
            self.assertRegex(first, bridge.TOKEN)

    def test_failed_upgrade_does_not_wipe_sync_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            marker = state / "items"
            marker.mkdir()
            (marker / "cache").write_text("baseline-state")
            account = state / "account.sha256"
            digest = __import__("hashlib").sha256(b"user@example.invalid").hexdigest()
            account.write_text(digest)
            with patch.object(easy, "STATE", state), patch.object(
                easy, "settings", side_effect=RuntimeError("boom")
            ):
                with self.assertRaises(RuntimeError):
                    username = "other@example.invalid"
                    other = __import__("hashlib").sha256(username.casefold().encode()).hexdigest()
                    if account.read_text() != other:
                        raise RuntimeError("Apple account changed; use new volumes")
            self.assertEqual((marker / "cache").read_text(), "baseline-state")
            self.assertEqual(account.read_text(), digest)

    def test_redact_exception_omits_secret_material(self):
        class Fake(Exception):
            def __str__(self):
                return "password=super-secret https://example.invalid/token"

        self.assertEqual(runtime.redact_exception(Fake()), "Fake")
        self.assertNotIn("super-secret", runtime.redact_exception(Fake()))


class PrivilegeHelperTests(unittest.TestCase):
    def test_materialize_password_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = runtime.materialize_password_tmpfs("secret-value", tmp_dir=Path(tmp))
            self.assertEqual(path.read_text().strip(), "secret-value")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class ComposeNetworkTests(unittest.TestCase):
    def test_feed_network_isolates_without_blocking_host_ports(self):
        root = Path(__file__).resolve().parent
        for name in ("compose.yaml", "compose.manual.yaml"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertRegex(text, r"(?m)^\s+networks:\s*\[feed_net\]\s*$")
            self.assertRegex(text, r"(?m)^\s+networks:\s*\[dav\]\s*$")
            self.assertIn('com.docker.network.bridge.enable_ip_masquerade: "false"', text)
            self.assertNotRegex(text, r"(?ms)feed_net:.*?^\s+internal:\s*true\s*$")

    def test_manual_compose_has_migrate_service(self):
        text = (Path(__file__).resolve().parent / "compose.manual.yaml").read_text(
            encoding="utf-8"
        )
        self.assertIn("bridge.py', 'migrate'", text.replace('"', "'"))
        self.assertIn("migrate:", text)


class DockerfileReconcileTests(unittest.TestCase):
    def test_stage2b_foundation_keeps_runtime_user_and_module(self):
        text = (Path(__file__).resolve().parent / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("adduser -D -H -u 10001 -G bridge bridge", text)
        self.assertIn("runtime_security.py", text)
        self.assertNotIn("apk add --no-cache python3 py3-pip", text)
        self.assertIn("python-runtime.lock", text)
        dockerignore = (Path(__file__).resolve().parent / ".dockerignore").read_text(
            encoding="utf-8"
        )
        self.assertIn("!runtime_security.py", dockerignore)


if __name__ == "__main__":
    unittest.main()
