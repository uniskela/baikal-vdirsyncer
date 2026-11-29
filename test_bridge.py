import base64
import http.server
import json
from pathlib import Path
# json used by publish index assertions
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import venv
import bridge

ICS = b'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n'

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_vdir_child_rejects_missing_and_incompatible_package(self):
        venv.create(self.dir, with_pip=False)
        python = self.dir / 'bin' / 'python'
        purelib = subprocess.check_output(
            [str(python), '-IB', '-c', "import sysconfig; print(sysconfig.get_path('purelib'))"],
            text=True, timeout=15,
        ).strip()
        package = Path(purelib) / 'vdirsyncer'
        for installed in (False, True):
            with self.subTest(installed=installed):
                if installed:
                    (package / 'storage').mkdir(parents=True)
                    (package / '__init__.py').touch()
                    (package / 'storage' / 'bridge_transport.py').touch()
                result = subprocess.run(
                    [str(python), '-IB', bridge.__file__, '_vdir', '--version'],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Required patched vdirsyncer is missing or incompatible', result.stderr)

    def test_config_guard(self):
        template = Path('config/vdirsyncer.example.ini').read_text().replace('REPLACE_APPLE_ACCOUNT_EMAIL', 'test@example.invalid').replace('REPLACE_ICLOUD_COLLECTION_ID', 'abc')
        p = self.dir / 'config'
        with patch.object(bridge, 'CONFIG', p):
            p.write_text(template)
            self.assertEqual(bridge.load_config()[1], [['personal', 'abc', 'personal']])
            p.write_text(template.replace('read_only = true', 'read_only = false'))
            with self.assertRaises(ValueError): bridge.load_config()
            p.write_text(template.replace('[pair mirror]', '[pair mirror]\nimplicit = "create"'))
            with self.assertRaises(ValueError): bridge.load_config()
            p.write_text(template.replace('[["personal", "abc", "personal"]]', '["from a"]'))
            with self.assertRaises(ValueError): bridge.load_config()

    def test_export_auth_and_ics(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                if self.path != '/dav.php/calendars/phonebox/personal/?export' or self.headers['Authorization'] != 'Basic ' + base64.b64encode(b'phonebox:test').decode():
                    self.send_error(401); return
                self.send_response(200); self.send_header('Content-Type', 'text/calendar; charset=utf-8'); self.end_headers(); self.wfile.write(ICS)
        srv = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
        resolve = socket.getaddrinfo
        def fixture_dns(host, port, *args, **kwargs):
            self.assertEqual((host, port), ('baikal', 80))
            return resolve('127.0.0.1', srv.server_port, *args, **kwargs)
        try:
            with patch('socket.getaddrinfo', side_effect=fixture_dns):
                self.assertEqual(bridge.fetch_export('personal', 'test'), ICS)
                with self.assertRaises(urllib.error.HTTPError):
                    bridge.fetch_export('personal', 'bad')
        finally:
            srv.shutdown(); srv.server_close(); t.join()

    def test_failed_export_keeps_old_feeds(self):
        old = self.dir / 'personal.ics'; old.write_bytes(b'old')
        mappings = [['personal','a','personal'],['work','b','work']]
        with patch.object(bridge, 'FEEDS', self.dir), patch.object(bridge, 'secret', return_value='test'), patch.object(bridge, 'fetch_export', side_effect=[ICS, ValueError('fail')]):
            with self.assertRaises(ValueError): bridge.publish(mappings)
            self.assertEqual(old.read_bytes(), b'old')
            self.assertEqual(list(self.dir.iterdir()), [old])
        with patch.object(bridge, 'FEEDS', self.dir), patch.object(bridge, 'secret', return_value='test'), patch.object(bridge, 'fetch_export', return_value=ICS):
            bridge.publish(mappings, index=[{'name':'Personal','file':'personal.ics'},{'name':'Work','file':'work.ics'}])
            self.assertEqual(old.read_bytes(), ICS)
            self.assertEqual((self.dir/'work.ics').read_bytes(), ICS)
            self.assertEqual(json.loads((self.dir/'index.json').read_text())[1]['file'], 'work.ics')

if __name__ == '__main__': unittest.main()
