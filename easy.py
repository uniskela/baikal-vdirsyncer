"""Automated first-run provisioning and iCloud read-only replication."""
import asyncio
import configparser
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import time
from urllib.parse import urlsplit
import bridge

CONFIG = Path('/config/baikal.yaml')
DB = Path('/data/db/db.sqlite')
SCHEMA = Path('/etc/bf/src/baikal/Core/Resources/Db/SQLite/db.sql')
LOCAL = Path('/local-secrets/baikal-password')
FEED = Path('/feed-secrets/feed-token')
STATE = Path('/sync-state')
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
    value = path.read_text().strip()
    if not bridge.TOKEN.fullmatch(value):
        raise ValueError('Invalid stored secret')
    return value

def provision():
    password = get_or_create(LOCAL)
    get_or_create(FEED)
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
    username = os.environ.get('ICLOUD_USERNAME','').strip()
    password = os.environ.get('ICLOUD_APP_PASSWORD','').strip()
    if not username or not password:
        raise ValueError('Set ICLOUD_USERNAME and ICLOUD_APP_PASSWORD')
    selection = os.environ.get('ICLOUD_CALENDARS','').strip()
    if selection == 'all':
        names = None
    else:
        names = json.loads(selection)
        if not isinstance(names,list) or not names or any(not isinstance(n,str) or not n for n in names):
            raise ValueError('ICLOUD_CALENDARS must be all or a JSON array of exact calendar names')
    return username,password,names

def alias_for(collection):
    return 'calendar-' + hashlib.sha256(collection.encode()).hexdigest()[:24]

def apple_collection_url(url):
    p = urlsplit(url)
    return p.scheme == 'https' and p.hostname is not None and (p.hostname == 'icloud.com' or p.hostname.endswith('.icloud.com')) and not p.username and not p.password

async def discover_and_create(username,password,names,local_password):
    import aiohttp
    from vdirsyncer.storage.dav import CalDAVStorage
    async with aiohttp.TCPConnector() as connector:
        src = dict(url=APPLE_URL,username=username,password=password,read_only=True,item_types=['VEVENT'],connector=connector)
        dst = dict(url=LOCAL_URL,username='phonebox',password=local_password,auth='basic',connector=connector)
        discovered = {}
        async for args in CalDAVStorage.discover(**src):
            if not apple_collection_url(args['url']):
                raise RuntimeError('Unexpected iCloud collection URL')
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

def sync():
    username,password,names = settings()
    local_password = LOCAL.read_text().strip()
    STATE.mkdir(exist_ok=True)
    # Refuse account changes on an existing replica; separate deployment required.
    account = STATE / 'account.sha256'
    digest = hashlib.sha256(username.casefold().encode()).hexdigest()
    if account.exists() and account.read_text() != digest:
        raise RuntimeError('Apple account changed; use new volumes')
    if not account.exists():
        atomic_write(account,digest)
    mappings,index = asyncio.run(asyncio.wait_for(discover_and_create(username,password,names,local_password), timeout=120))
    cfg = configparser.ConfigParser(interpolation=None)
    cfg['general'] = {'status_path':json.dumps(str(STATE)+'/')}
    cfg['pair mirror'] = {k:json.dumps(v) for k,v in dict(a='icloud',b='baikal',collections=mappings,conflict_resolution='a wins',partial_sync='revert').items()}
    cfg['storage icloud'] = {k:json.dumps(v) for k,v in {'type':'caldav','url':APPLE_URL,'username':username,
        'password.fetch':['command','printenv','ICLOUD_APP_PASSWORD'],'read_only':True,'item_types':['VEVENT']}.items()}
    cfg['storage baikal'] = {k:json.dumps(v) for k,v in {'type':'caldav','url':LOCAL_URL,'username':'phonebox',
        'password.fetch':['command','cat',str(LOCAL)],'auth':'basic','read_only':False,'item_types':['VEVENT']}.items()}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/'config'
        with path.open('w') as f: cfg.write(f)
        # Missing collections must fail rather than prompt to create anything on Apple.
        import subprocess
        for cmd in ('discover','sync'):
            subprocess.run([bridge.VDIR,'-c',str(path),cmd,'mirror'],check=True,stdin=subprocess.DEVNULL,timeout=900)
    # Preserve last successful feeds on sync/export failure.
    bridge.secret = lambda name: local_password
    bridge.publish(mappings)
    atomic_write(bridge.FEEDS/'index.json',json.dumps(index,ensure_ascii=False))
    print('Sync succeeded:',len(index),'calendar(s)',flush=True)

def main():
    role = sys.argv[1]
    if role == 'setup':
        provision()
    elif role == 'feed':
        bridge.secret = lambda name: FEED.read_text().strip()
        bridge.serve()
    elif role == 'sync':
        while True:
            try:
                sync()
            except Exception as e:
                print('Sync failed:',type(e).__name__, '- previous feeds retained',flush=True)
            time.sleep(max(60,int(os.getenv('SYNC_INTERVAL','300'))))
    else:
        raise SystemExit('Unknown role')

if __name__ == '__main__':
    main()
