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
import subprocess
import sys
import sysconfig
import tempfile
import time
import urllib.parse
import urllib.request

CONFIG = Path('/bridge-config/vdirsyncer.ini')
SECRET = Path('/run/bridge-secrets')
STATUS_PATH = '/sync-state/'
FEEDS = Path('/feeds')
VDIRSYNCER_SOURCE_SHA256 = '705e0135fc5db4d5e417faef812d2299ece83c873ab617ef05681efead3a541a'
SLUG = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}')
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
MAX_BYTES = 32 * 1024 * 1024


def secret(name):
    value = (SECRET / name).read_text().strip()
    if not value or '\n' in value or '\r' in value:
        raise ValueError('Missing or invalid secret: ' + name)
    return value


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


def publish(mappings):
    password = secret('baikal-password')
    # Stage every export before changing the live feeds. A failed fetch leaves the last good copies intact.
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
        for src, dest in staged:
            os.replace(src, dest)
        keep = {dest for _, dest in staged}
        for old in FEEDS.glob('*.ics'):
            if old not in keep:
                old.unlink()
    finally:
        for src, _ in staged:
            src.unlink(missing_ok=True)


def sync_once():
    _, mappings = load_config()
    secret('icloud-password')
    # No auto-discovery, no force-delete, no metadata sync, no Apple writes.
    run_vdir(['sync', 'mirror'], timeout=900)
    publish(mappings)
    print(time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'Sync and export succeeded', flush=True)


def serve():
    token = secret('feed-token')
    if not TOKEN.fullmatch(token):
        raise ValueError('Feed token must be generated by init-secrets.sh')
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # The URL is a bearer secret; never log it.
        def do_HEAD(self):
            self.respond(False)
        def do_GET(self):
            self.respond(True)
        def respond(self, body):
            match = re.fullmatch(r'/ical/([A-Za-z0-9_-]{43})/([A-Za-z0-9][A-Za-z0-9_-]{0,63}\.ics|index\.json)', self.path)
            if not match or not hmac.compare_digest(match[1], token):
                self.send_error(404)
                return
            path = FEEDS / match[2]
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8' if path.suffix == '.json' else 'text/calendar; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            if body:
                self.wfile.write(data)
    http.server.ThreadingHTTPServer(('0.0.0.0', 8090), Handler).serve_forever()


def main():
    command = sys.argv[1] if len(sys.argv) == 2 else ''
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
                print('Sync/export failed:', type(e).__name__, '- keeping last successful feeds; inspect vdirsyncer output or run once', file=sys.stderr, flush=True)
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
