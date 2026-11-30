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
    """Publish staged ICS feeds and optional index with generation-safe ordering.

    Guarantees (not a single multi-file filesystem transaction):
    - Every payload is fully staged and fsynced before any visible replace.
    - Each individual replace uses an atomic rename (no truncated visible files).
    - ICS files are replaced before index.json so the index never points at a
      missing newly published file.
    - Withdrawal of obsolete .ics files happens only after the index update.
    - A crash mid-replace can leave a mixed generation of complete old/new
      files; last-good content remains for files not yet replaced.
    - A failed export before replace begins leaves previous feeds and index
      intact.
    """
    password = secret('baikal-password')
    staged_ics = []
    staged_index = None
    try:
        for alias, _, uri in mappings:
            data = fetch_export(uri, password)
            with tempfile.NamedTemporaryFile(dir=FEEDS, prefix='.staged-', delete=False) as f:
                tmp = Path(f.name)
                staged_ics.append((tmp, FEEDS / (alias + '.ics')))
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        if index is not None:
            payload = json.dumps(index, ensure_ascii=False).encode()
            with tempfile.NamedTemporaryFile(dir=FEEDS, prefix='.staged-index-', delete=False) as f:
                tmp = Path(f.name)
                staged_index = (tmp, FEEDS / 'index.json')
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
        # Visible replaces: ICS first, then index, then withdraw.
        for src, dest in staged_ics:
            os.replace(src, dest)
        if staged_index is not None:
            os.replace(staged_index[0], staged_index[1])
        keep = {dest for _, dest in staged_ics}
        if index is None:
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
        for old in FEEDS.glob('*.ics'):
            if old not in keep:
                old.unlink()
    finally:
        for src, _ in staged_ics:
            src.unlink(missing_ok=True)
        if staged_index is not None:
            staged_index[0].unlink(missing_ok=True)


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
    """Limit concurrent feed handlers; inactivity + absolute deadlines."""

    daemon_threads = True
    request_queue_size = runtime.MAX_FEED_CONNECTIONS

    def __init__(
        self,
        address,
        handler,
        max_connections=runtime.MAX_FEED_CONNECTIONS,
        absolute_timeout=runtime.FEED_ABSOLUTE_TIMEOUT,
        inactivity_timeout=runtime.FEED_REQUEST_TIMEOUT,
    ):
        self._connection_slots = threading.BoundedSemaphore(max_connections)
        self.absolute_timeout = absolute_timeout
        self.inactivity_timeout = inactivity_timeout
        # CPython sockets often lack __dict__; keep deadlines/timers off-object.
        self._deadlines = {}
        self._deadline_timers = {}
        self._deadlines_lock = threading.Lock()
        super().__init__(address, handler)

    def get_request(self):
        conn, addr = super().get_request()
        deadline = time.monotonic() + self.absolute_timeout
        with self._deadlines_lock:
            self._deadlines[id(conn)] = deadline
        conn.settimeout(runtime.socket_timeout_for(deadline, self.inactivity_timeout))
        return conn, addr

    def deadline_for(self, request):
        with self._deadlines_lock:
            return self._deadlines.get(id(request))

    def _cancel_deadline_timer(self, request):
        """Cancel the absolute-deadline timer and drop deadline bookkeeping."""
        with self._deadlines_lock:
            timer = self._deadline_timers.pop(id(request), None)
            self._deadlines.pop(id(request), None)
        if timer is not None:
            timer.cancel()

    def _arm_absolute_deadline(self, request):
        """Close the socket at the absolute deadline even if bytes keep arriving."""
        deadline = self.deadline_for(request)
        if deadline is None:
            return
        delay = max(0.0, deadline - time.monotonic())

        def killer():
            for op in (
                lambda: request.shutdown(socket.SHUT_RDWR),
                request.close,
            ):
                try:
                    op()
                except OSError:
                    pass
            with self._deadlines_lock:
                self._deadline_timers.pop(id(request), None)
                self._deadlines.pop(id(request), None)

        timer = threading.Timer(delay, killer)
        timer.daemon = True
        with self._deadlines_lock:
            self._deadline_timers[id(request)] = timer
        timer.start()

    def process_request(self, request, client_address):
        if not self._connection_slots.acquire(blocking=False):
            try:
                request.close()
            except OSError:
                pass
            return
        self._arm_absolute_deadline(request)
        try:
            super().process_request(request, client_address)
        except Exception:
            self._cancel_deadline_timer(request)
            self._connection_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._cancel_deadline_timer(request)
            self._connection_slots.release()


def serve(bind=('0.0.0.0', 8090), absolute_timeout=None, inactivity_timeout=None):
    token = secret('feed-token')
    if not TOKEN.fullmatch(token):
        raise ValueError('Feed token must be generated by init-secrets.sh')
    abs_timeout = runtime.FEED_ABSOLUTE_TIMEOUT if absolute_timeout is None else absolute_timeout
    idle_timeout = runtime.FEED_REQUEST_TIMEOUT if inactivity_timeout is None else inactivity_timeout

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = runtime.FEED_HEADER_TIMEOUT

        def log_message(self, *args):
            pass  # The URL is a bearer secret; never log it.

        def _refresh_timeout(self, inactivity):
            deadline = self.server.deadline_for(self.request)
            if deadline is None:
                self.request.settimeout(inactivity)
                return
            self.request.settimeout(runtime.socket_timeout_for(deadline, inactivity))

        def handle_one_request(self):
            try:
                self._refresh_timeout(self.timeout)
            except TimeoutError:
                self.close_connection = True
                return
            return super().handle_one_request()

        def do_HEAD(self):
            self.respond(send_body=False)

        def do_GET(self):
            self.respond(send_body=True)

        def respond(self, send_body):
            try:
                self._refresh_timeout(self.timeout)
            except TimeoutError:
                self.close_connection = True
                return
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
            with path.open('rb') as handle:
                while True:
                    try:
                        self._refresh_timeout(idle_timeout)
                    except TimeoutError:
                        self.close_connection = True
                        return
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

    server = BoundedThreadingHTTPServer(
        bind,
        Handler,
        absolute_timeout=abs_timeout,
        inactivity_timeout=idle_timeout,
    )
    server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.serve_forever()


def prepare_manual_runtime(role):
    """Cache secrets and verify/migrate writable volumes; drop root if present."""
    if role == 'serve':
        preload_secrets('feed-token')
    else:
        preload_secrets('icloud-password', 'baikal-password')
        # Fail closed unless volumes are writable by uid 10001 (or we are root
        # and can migrate). Host-mounted secret files are never modified.
        runtime.prepare_sync_volumes(Path(STATUS_PATH), FEEDS)
    runtime.drop_privileges()


def migrate_manual_volumes():
    """Root-only ownership repair for manual Compose deployments."""
    if os.geteuid() != 0:
        raise RuntimeError('bridge.py migrate must run as root')
    runtime.migrate_writable_volumes(Path(STATUS_PATH), FEEDS)
    print('Manual volumes migrated for bridge uid', runtime.BRIDGE_UID, flush=True)


def main():
    command = sys.argv[1] if len(sys.argv) == 2 else ''
    if command == 'migrate':
        migrate_manual_volumes()
        return
    # Privilege drop only for long-running Compose roles. One-shot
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
        raise SystemExit('Use list, discover, once, loop, serve or migrate')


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
