#!/usr/bin/env python3
"""One-way sync and cached private ICS endpoint. No Apple credentials in feed role."""
import base64
import configparser
import hashlib
import hmac
import http.server
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runtime_security as runtime

CONFIG = Path('/bridge-config/vdirsyncer.ini')
SECRET = Path('/run/bridge-secrets')
STATUS_PATH = '/sync-state/'
FEEDS = Path('/feeds')
VDIRSYNCER_SOURCE_SHA256 = '705e0135fc5db4d5e417faef812d2299ece83c873ab617ef05681efead3a541a'
SLUG = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}')
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
MAX_BYTES = runtime.MAX_FEED_BYTES


_SECRET_CACHE = {}


def secret(name):
    if name in _SECRET_CACHE:
        return _SECRET_CACHE[name]
    value = (SECRET / name).read_text().strip()
    if not value or '\n' in value or '\r' in value:
        raise ValueError('Missing or invalid secret: ' + name)
    return value


def preload_secrets(*names):
    """Cache secrets before dropping root so root-only files remain usable."""
    for name in names:
        _SECRET_CACHE[name] = secret(name)


def load_config(discovery=False):
    cfg = configparser.ConfigParser(interpolation=None)
    with CONFIG.open() as f:
        cfg.read_file(f)
    def val(section, key):
        return json.loads(cfg[section][key])
    if set(cfg.sections()) != {'general', 'pair mirror', 'storage icloud', 'storage baikal'}:
        raise ValueError('Unexpected configuration sections')
    expected = {
        ('general', 'status_path'): STATUS_PATH,
        ('pair mirror', 'a'): 'icloud', ('pair mirror', 'b'): 'baikal',
        ('pair mirror', 'conflict_resolution'): 'a wins', ('pair mirror', 'partial_sync'): 'revert',
        ('storage icloud', 'type'): 'caldav', ('storage icloud', 'url'): 'https://caldav.icloud.com/',
        ('storage icloud', 'read_only'): True, ('storage icloud', 'item_types'): ['VEVENT'],
        ('storage icloud', 'password.fetch'): ['command', 'cat', str(SECRET / 'icloud-password')],
        ('storage baikal', 'type'): 'caldav', ('storage baikal', 'url'): 'http://baikal/dav.php/',
        ('storage baikal', 'username'): 'phonebox', ('storage baikal', 'auth'): 'basic',
        ('storage baikal', 'read_only'): False, ('storage baikal', 'item_types'): ['VEVENT'],
        ('storage baikal', 'password.fetch'): ['command', 'cat', str(SECRET / 'baikal-password')],
    }
    for (s,k), v in expected.items():
        if val(s,k) != v:
            raise ValueError(f'Unsafe or unexpected setting: {s}/{k}')
    allowed = {s: {k for sec,k in expected if sec == s} for s in cfg.sections()}
    allowed['storage icloud'].add('username')
    allowed['pair mirror'].add('collections')
    for s, keys in allowed.items():
        if set(cfg[s]) != keys:
            raise ValueError(f'Unexpected settings in {s}; keep the supplied template')
    user = val('storage icloud', 'username')
    if not isinstance(user, str) or not user or user.startswith('REPLACE_'):
        raise ValueError('Set Apple account username first')
    mappings = val('pair mirror', 'collections')
    if not discovery:
        if not isinstance(mappings, list) or not mappings:
            raise ValueError('Explicit calendar mappings required')
        for m in mappings:
            if (not isinstance(m, list) or len(m) != 3 or not all(isinstance(x, str) for x in m)
                or not SLUG.fullmatch(m[0]) or not m[1] or m[1].startswith('REPLACE_')
                or not SLUG.fullmatch(m[2])):
                raise ValueError('Invalid mapping; use explicit collection IDs and safe local slugs')
        if any(len(set(m[i] for m in mappings)) != len(mappings) for i in range(3)):
            raise ValueError('Duplicate calendar mapping')
    return cfg, mappings


def require_patched_vdirsyncer():
    # Digest of the 0.21.0 wheel's Python sources after applying the bridge patch.
    package = Path(sysconfig.get_path('purelib')) / 'vdirsyncer'
    spec = find_spec('vdirsyncer')
    error = 'Required patched vdirsyncer is missing or incompatible'
    if spec is None or spec.origin != str(package / '__init__.py'):
        raise RuntimeError(error)
    digest = hashlib.sha256()
    try:
        for path in sorted(package.rglob('*')):
            if path.is_dir():
                continue
            if not path.is_file() or path.suffix != '.py':
                raise RuntimeError(error)
            digest.update(path.relative_to(package).as_posix().encode() + b'\0')
            digest.update(path.read_bytes() + b'\0')
    except OSError:
        raise RuntimeError(error) from None
    if digest.hexdigest() != VDIRSYNCER_SOURCE_SHA256:
        raise RuntimeError(error)


def run_vdir(args, config=None, timeout=None, stdin=None):
    command = [sys.executable, '-IB', str(Path(__file__).resolve()), '_vdir', '-c', str(config or CONFIG), *args]
    subprocess.run(command, check=True, timeout=timeout, stdin=stdin)


def list_calendars():
    cfg, _ = load_config(discovery=True)
    # Separate ephemeral pair: discovers iCloud calendars but cannot sync anything into Baikal.
    with tempfile.TemporaryDirectory() as tmp:
        cfg['general']['status_path'] = json.dumps(tmp + '/status/')
        cfg['pair mirror']['collections'] = '["from a"]'
        cfg['pair mirror']['b'] = '"scratch"'
        cfg.remove_section('storage baikal')
        cfg['storage scratch'] = {'type': '"filesystem"', 'path': json.dumps(tmp + '/scratch/'), 'fileext': '".ics"'}
        path = Path(tmp) / 'config'
        with path.open('w') as f:
            cfg.write(f)
        run_vdir(['discover', 'mirror'], path)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_export(uri, password):
    url = 'http://baikal/dav.php/calendars/phonebox/' + urllib.parse.quote(uri, safe='') + '/?export'
    auth = base64.b64encode(('phonebox:' + password).encode()).decode()
    request = urllib.request.Request(url, headers={'Authorization': 'Basic ' + auth, 'Accept': 'text/calendar'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=60) as response:
        if response.status != 200 or response.headers.get_content_type() != 'text/calendar':
            raise ValueError('Baikal returned non-calendar content')
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('ICS export exceeds size limit')
    lines = data.strip().splitlines()
    if not lines or lines[0] != b'BEGIN:VCALENDAR' or lines[-1] != b'END:VCALENDAR':
        raise ValueError('Malformed ICS envelope')
    return data


def publish(mappings, index=None):
    """Atomically publish staged ICS feeds and optional index.

    A failed export leaves previous feeds and index intact. When index is
    provided, feeds and index.json are replaced together. Calendars absent
    from mappings are withdrawn (their .ics files are removed after a
    successful publish).
    """
    password = secret('baikal-password')
    staged = []
    try:
        for alias, _, uri in mappings:
            data = fetch_export(uri, password)
            with tempfile.NamedTemporaryFile(dir=FEEDS, prefix='.staged-', delete=False) as f:
                tmp = Path(f.name)
                staged.append((tmp, FEEDS / (alias + '.ics')))
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        index_dest = None
        if index is not None:
            payload = json.dumps(index, ensure_ascii=False).encode()
            with tempfile.NamedTemporaryFile(dir=FEEDS, prefix='.staged-index-', delete=False) as f:
                tmp = Path(f.name)
                index_dest = FEEDS / 'index.json'
                staged.append((tmp, index_dest))
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
        for src, dest in staged:
            os.replace(src, dest)
        keep = {dest for _, dest in staged}
        for old in FEEDS.glob('*.ics'):
            if old not in keep:
                old.unlink()
        # Withdrawals must not leave an obsolete index pointing at removed feeds.
        if index is None and index_dest is None:
            index_path = FEEDS / 'index.json'
            if index_path.is_file():
                try:
                    current = json.loads(index_path.read_text(encoding='utf-8'))
                except (OSError, json.JSONDecodeError):
                    current = None
                if isinstance(current, list):
                    keep_names = {dest.name for dest in keep}
                    filtered = [entry for entry in current
                                if isinstance(entry, dict) and entry.get('file') in keep_names]
                    if filtered != current:
                        atomic_json(index_path, filtered)
    finally:
        for src, _ in staged:
            src.unlink(missing_ok=True)


def atomic_json(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.staged-json-', delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(json.dumps(data, ensure_ascii=False).encode())
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def sync_once():
    _, mappings = load_config()
    secret('icloud-password')
    # No auto-discovery, no force-delete, no metadata sync, no Apple writes.
    run_vdir(['sync', 'mirror'], timeout=900)
    publish(mappings)
    print(time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'Sync and export succeeded', flush=True)


class BoundedThreadingHTTPServer(http.server.ThreadingHTTPServer):
    """Limit concurrent feed handlers and apply socket timeouts."""

    daemon_threads = True
    request_queue_size = runtime.MAX_FEED_CONNECTIONS

    def __init__(self, address, handler, max_connections=runtime.MAX_FEED_CONNECTIONS):
        self._connection_slots = threading.BoundedSemaphore(max_connections)
        super().__init__(address, handler)

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(runtime.FEED_REQUEST_TIMEOUT)
        return conn, addr

    def process_request(self, request, client_address):
        if not self._connection_slots.acquire(blocking=False):
            try:
                request.close()
            except OSError:
                pass
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()


def serve():
    token = secret('feed-token')
    if not TOKEN.fullmatch(token):
        raise ValueError('Feed token must be generated by init-secrets.sh')

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = runtime.FEED_HEADER_TIMEOUT

        def log_message(self, *args):
            pass  # The URL is a bearer secret; never log it.

        def do_HEAD(self):
            self.respond(send_body=False)

        def do_GET(self):
            self.respond(send_body=True)

        def respond(self, send_body):
            match = re.fullmatch(
                r'/ical/([A-Za-z0-9_-]{43})/([A-Za-z0-9][A-Za-z0-9_-]{0,63}\.ics|index\.json)',
                self.path,
            )
            if not match or not hmac.compare_digest(match[1], token):
                self.send_error(404)
                return
            name = match[2]
            try:
                path = runtime.safe_feed_path(FEEDS, name)
            except FileNotFoundError:
                self.send_error(404)
                return
            except ValueError as exc:
                if 'size limit' in str(exc):
                    self.send_error(413)
                else:
                    self.send_error(404)
                return
            size = path.stat().st_size
            self.send_response(200)
            self.send_header(
                'Content-Type',
                'application/json; charset=utf-8' if path.suffix == '.json' else 'text/calendar; charset=utf-8',
            )
            self.send_header('Content-Length', str(size))
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            if not send_body:
                return
            # Stream the file; never load the whole calendar into memory.
            with path.open('rb') as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

    server = BoundedThreadingHTTPServer(('0.0.0.0', 8090), Handler)
    server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.serve_forever()


def prepare_manual_runtime(role):
    """Load secrets, repair writable volumes, then drop root."""
    if role == 'serve':
        preload_secrets('feed-token')
    else:
        preload_secrets('icloud-password', 'baikal-password')
        runtime.prepare_sync_volumes(Path(STATUS_PATH), FEEDS)
    runtime.drop_privileges()


def main():
    command = sys.argv[1] if len(sys.argv) == 2 else ''
    # Drop privileges only for long-running Compose roles. One-shot
    # list/discover/once keep the caller identity so synthetic tests and
    # interactive maintenance can use temporary configs.
    if command in {'loop', 'serve'}:
        prepare_manual_runtime('serve' if command == 'serve' else 'sync')
    if command == 'list':
        list_calendars()
    elif command == 'discover':
        load_config()
        run_vdir(['discover', 'mirror'])
    elif command == 'once':
        sync_once()
    elif command == 'serve':
        serve()
    elif command == 'loop':
        interval = max(60, int(os.environ.get('SYNC_INTERVAL', '300')))
        while True:
            try:
                sync_once()
            except Exception as e:
                # Do not emit URLs, credentials or raw HTTP response bodies.
                print(
                    'Sync/export failed:',
                    runtime.redact_exception(e),
                    '- keeping last successful feeds; inspect vdirsyncer output or run once',
                    file=sys.stderr,
                    flush=True,
                )
            time.sleep(interval)
    else:
        raise SystemExit('Use list, discover, once, loop or serve')


if __name__ == '__main__':
    if sys.argv[1:2] == ['_vdir']:
        try:
            require_patched_vdirsyncer()
        except RuntimeError as e:
            raise SystemExit(str(e)) from None
        from vdirsyncer.cli import app
        app(args=sys.argv[2:], prog_name='vdirsyncer')
    else:
        main()
