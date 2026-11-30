"""Automated first-run provisioning and iCloud read-only replication."""
import asyncio
import configparser
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge
import runtime_security as runtime

CONFIG = Path('/config/baikal.yaml')
DB = Path('/data/db/db.sqlite')
SCHEMA = Path('/etc/bf/src/baikal/Core/Resources/Db/SQLite/db.sql')
LOCAL = Path('/local-secrets/baikal-password')
FEED = Path('/feed-secrets/feed-token')
STATE = Path('/sync-state')
FEEDS = Path('/feeds')
ICLOUD_USER_FILE = Path('/run/icloud-credentials/username')
ICLOUD_PASS_FILE = Path('/run/icloud-credentials/password')
REALM = 'BaikalDAV'
LOCAL_URL = 'http://baikal/dav.php/'
APPLE_URL = 'https://caldav.icloud.com/'

def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data.encode())
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

def get_or_create(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        atomic_write(path, secrets.token_urlsafe(32) + '\n')
        if os.geteuid() == 0:
            os.chown(path, runtime.BRIDGE_UID, runtime.BRIDGE_GID)
            os.chmod(path, 0o600)
    value = path.read_text().strip()
    if not bridge.TOKEN.fullmatch(value):
        raise ValueError('Invalid stored secret')
    return value

def _repair_generated_secret_dir(directory: Path) -> None:
    """Chown Compose-managed secret volumes only (not host bind mounts)."""
    if os.geteuid() != 0:
        return
    if directory.is_symlink():
        raise RuntimeError(f'Refusing secret directory symlink: {directory}')
    directory.mkdir(parents=True, exist_ok=True)
    os.chown(directory, runtime.BRIDGE_UID, runtime.BRIDGE_GID)
    os.chmod(directory, 0o755)
    for child in directory.iterdir():
        if child.is_symlink():
            raise RuntimeError(f'Refusing symlinked secret: {child}')
        if child.is_file():
            os.chown(child, runtime.BRIDGE_UID, runtime.BRIDGE_GID)
            os.chmod(child, 0o640)


def provision():
    password = get_or_create(LOCAL)
    get_or_create(FEED)
    # Compose starts sync/feed as uid 10001 with cap_drop ALL. Ownership of
    # Compose-managed secret volumes and nested sync-state/feeds must be
    # repaired here (root). Host-mounted Apple credential files are never
    # modified; operators chmod those bind mounts for uid 10001 themselves.
    if os.geteuid() == 0:
        _repair_generated_secret_dir(LOCAL.parent)
        _repair_generated_secret_dir(FEED.parent)
        runtime.migrate_writable_volumes(STATE, FEEDS)
        if LOCAL.stat().st_uid != runtime.BRIDGE_UID or FEED.stat().st_uid != runtime.BRIDGE_UID:
            raise RuntimeError('Failed to assign bridge ownership to generated secrets')
    DB.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    marker = DB.parent.parent / 'INSTALL_DISABLED'
    expected = hashlib.md5(f'phonebox:{REALM}:{password}'.encode()).hexdigest()
    if CONFIG.exists() or DB.exists():
        if not (CONFIG.is_file() and DB.is_file() and marker.is_file()):
            raise RuntimeError('Incomplete or foreign Baikal install; refusing overwrite')
        config = json.loads(CONFIG.read_text())
        if config['system']['configured_version'] != '0.13.0' or config['system']['dav_auth_type'] != 'Basic':
            raise RuntimeError('Unexpected Baikal config; refusing overwrite')
        with sqlite3.connect(DB) as db:
            row = db.execute("SELECT digesta1 FROM users WHERE username='phonebox'").fetchone()
        if row != (expected,):
            raise RuntimeError('Local account mismatch; refusing overwrite')
        print('Baikal already provisioned', flush=True)
        return
    with sqlite3.connect(DB) as db:
        db.executescript(SCHEMA.read_text())
        db.execute('INSERT INTO users(username,digesta1) VALUES (?,?)', ('phonebox', expected))
        db.execute('INSERT INTO principals(uri,email,displayname) VALUES (?,?,?)',
                   ('principals/phonebox', 'phonebox@localhost.invalid', 'PhoneBox bridge'))
    cfg = {'system': {'configured_version':'0.13.0','timezone':os.getenv('TZ','Australia/Sydney'),
        'card_enabled':False,'cal_enabled':True,'dav_auth_type':'Basic',
        'admin_passwordhash':hashlib.sha256(('admin:'+REALM+':'+secrets.token_urlsafe(32)).encode()).hexdigest(),
        'auth_realm':REALM,'failed_access_message':'user %u authentication failure for Baikal',
        'base_uri':'','invite_from':''},
        'database':{'backend':'sqlite','sqlite_file':str(DB),'mysql_host':'','mysql_dbname':'',
        'mysql_username':'','mysql_password':'','mysql_ca_cert':'','pgsql_host':'','pgsql_dbname':'',
        'pgsql_username':'','pgsql_password':'','encryption_key':secrets.token_hex(32)}}
    atomic_write(CONFIG, json.dumps(cfg))
    marker.touch()
    print('Baikal provisioned', flush=True)

def settings():
    username, user_source = runtime.resolve_credential(
        'ICLOUD_USERNAME', 'ICLOUD_USERNAME_FILE', ICLOUD_USER_FILE
    )
    password, pass_source = runtime.resolve_credential(
        'ICLOUD_APP_PASSWORD', 'ICLOUD_APP_PASSWORD_FILE', ICLOUD_PASS_FILE
    )
    selection = os.environ.get('ICLOUD_CALENDARS','').strip()
    if selection == 'all':
        names = None
    else:
        names = json.loads(selection)
        if not isinstance(names,list) or not names or any(not isinstance(n,str) or not n for n in names):
            raise ValueError('ICLOUD_CALENDARS must be all or a JSON array of exact calendar names')
    return username, password, names, user_source, pass_source

def alias_for(collection):
    return 'calendar-' + hashlib.sha256(collection.encode()).hexdigest()[:24]

async def discover_and_create(username,password,names,local_password):
    bridge.require_patched_vdirsyncer()
    import aiohttp
    from vdirsyncer.storage.dav import CalDAVStorage
    async with aiohttp.TCPConnector() as connector:
        src = dict(instance_name='icloud',url=APPLE_URL,username=username,password=password,read_only=True,item_types=['VEVENT'],connector=connector)
        dst = dict(instance_name='baikal',url=LOCAL_URL,username='phonebox',password=local_password,auth='basic',connector=connector)
        discovered = {}
        async for args in CalDAVStorage.discover(**src):
            ident = args['collection']
            if ident in discovered:
                raise RuntimeError('Duplicate source collection ID')
            name = await CalDAVStorage(**args).get_meta('displayname')
            discovered[ident] = name or ident
        if names is not None and any(sum(v == n for v in discovered.values()) != 1 for n in names):
            raise ValueError('Calendar name missing or ambiguous; check ICLOUD_CALENDARS')
        selected = [(i,n) for i,n in discovered.items() if names is None or n in names]
        if not selected:
            raise ValueError('No matching iCloud calendars')
        existing = {a['collection'] async for a in CalDAVStorage.discover(**dst)}
        mappings = []
        index = []
        for ident,name in selected:
            alias = alias_for(ident)
            if alias not in existing:
                await CalDAVStorage.create_collection(alias, **dst)
            mappings.append([alias,ident,alias])
            index.append({'name':name,'file':alias+'.ics'})
        return mappings,index

_TMPFS_PASSWORD_PATH = None


def _password_fetch(pass_source, password):
    """Build vdirsyncer password.fetch without persisting into sync-state/feeds.

    File-based credentials are read directly from the approved read-only mount.
    Environment credentials are materialised only on tmpfs (/tmp) with mode 0600,
    reusing one path for the process lifetime until wiped after sync.
    Any obsolete password left under sync-state by earlier builds is purged.
    """
    global _TMPFS_PASSWORD_PATH
    runtime.purge_obsolete_sync_state_password(STATE)
    if pass_source == 'file':
        path = runtime.resolve_credential_path(
            'ICLOUD_APP_PASSWORD', 'ICLOUD_APP_PASSWORD_FILE', ICLOUD_PASS_FILE
        )
        if path is None:
            raise RuntimeError('File credential source missing path')
        return ['command', 'cat', str(path)]
    materialised = runtime.materialize_password_tmpfs(password, path=_TMPFS_PASSWORD_PATH)
    _TMPFS_PASSWORD_PATH = materialised
    return ['command', 'cat', str(materialised)]


def _wipe_tmpfs_password():
    global _TMPFS_PASSWORD_PATH
    runtime.wipe_password_tmpfs(_TMPFS_PASSWORD_PATH)
    _TMPFS_PASSWORD_PATH = None


def sync():
    username, password, names, _user_source, pass_source = _PRELOADED_SETTINGS or settings()
    local_password = bridge._SECRET_CACHE.get('baikal-password') or LOCAL.read_text().strip()
    STATE.mkdir(exist_ok=True)
    # Refuse account changes on an existing replica; separate deployment required.
    account = STATE / 'account.sha256'
    digest = hashlib.sha256(username.casefold().encode()).hexdigest()
    if account.exists() and account.read_text() != digest:
        raise RuntimeError('Apple account changed; use new volumes')
    if not account.exists():
        atomic_write(account,digest)
    mappings,index = asyncio.run(asyncio.wait_for(discover_and_create(username,password,names,local_password), timeout=120))
    password_fetch = _password_fetch(pass_source, password)
    try:
        cfg = configparser.ConfigParser(interpolation=None)
        cfg['general'] = {'status_path':json.dumps(str(STATE)+'/')}
        cfg['pair mirror'] = {k:json.dumps(v) for k,v in dict(a='icloud',b='baikal',collections=mappings,conflict_resolution='a wins',partial_sync='revert').items()}
        cfg['storage icloud'] = {k:json.dumps(v) for k,v in {'type':'caldav','url':APPLE_URL,'username':username,
            'password.fetch':password_fetch,'read_only':True,'item_types':['VEVENT']}.items()}
        cfg['storage baikal'] = {k:json.dumps(v) for k,v in {'type':'caldav','url':LOCAL_URL,'username':'phonebox',
            'password.fetch':['command','cat',str(LOCAL)],'auth':'basic','read_only':False,'item_types':['VEVENT']}.items()}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'config'
            with path.open('w') as f: cfg.write(f)
            for cmd in ('discover','sync'):
                bridge.run_vdir([cmd,'mirror'], path, timeout=900, stdin=subprocess.DEVNULL)
        # Preserve last successful feeds on sync/export failure; publish feeds+index together.
        bridge.secret = lambda name: local_password
        bridge.publish(mappings, index=index)
        print('Sync succeeded:',len(index),'calendar(s)',flush=True)
    finally:
        if pass_source == 'env':
            _wipe_tmpfs_password()

_PRELOADED_SETTINGS = None


def prepare_role(role):
    # Compose sets user 10001 for sync/feed. setup/migrate (root) must have
    # already repaired nested volume ownership; we fail closed if not usable.
    global _PRELOADED_SETTINGS
    if role == 'feed':
        bridge._SECRET_CACHE['feed-token'] = FEED.read_text().strip()
        bridge.secret = lambda name: bridge._SECRET_CACHE.get(name) or FEED.read_text().strip()
    elif role == 'sync':
        runtime.prepare_sync_volumes(STATE, FEEDS)
        _PRELOADED_SETTINGS = settings()
        bridge._SECRET_CACHE['baikal-password'] = LOCAL.read_text().strip()
        # Do not materialise Apple passwords here; sync() writes tmpfs only for
        # the duration of vdirsyncer and wipes afterwards.
    if role in {'sync', 'feed'}:
        runtime.drop_privileges()


def main():
    role = sys.argv[1]
    if role == 'setup':
        provision()
        return
    if role == 'migrate':
        if os.geteuid() != 0:
            raise SystemExit('migrate must run as root')
        runtime.migrate_writable_volumes(STATE, FEEDS)
        print('Writable volumes migrated for bridge uid', runtime.BRIDGE_UID, flush=True)
        return
    prepare_role(role)
    if role == 'feed':
        bridge.serve()
    elif role == 'sync':
        while True:
            try:
                sync()
            except Exception as e:
                print('Sync failed:', runtime.redact_exception(e), '- previous feeds retained', flush=True)
            time.sleep(max(60,int(os.getenv('SYNC_INTERVAL','300'))))
    else:
        raise SystemExit('Unknown role')

if __name__ == '__main__':
    main()
