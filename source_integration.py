"""Run with the patched vdirsyncer and the isolated TLS fixtures in test-source.sh."""

import asyncio
import base64
from collections import Counter
import http.server
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import aiohttp
from vdirsyncer.cli.config import Config
from vdirsyncer.cli.discover import _get_collections_cache_key
from vdirsyncer.storage.bridge_transport import DAVTransportError, SOURCE_METHODS
from vdirsyncer.storage.dav import CalDAVStorage

import bridge
import easy

DAV = "{DAV:}"
CAL = "{urn:ietf:params:xml:ns:caldav}"
BOOTSTRAP = "https://caldav.icloud.com"
SHARD = "https://p01-caldav.icloud.com"
OTHER_SHARD = "https://p02-caldav.icloud.com"
BAIKAL = "http://baikal"
SINK = "https://untrusted.invalid"
SOURCE_CAL = "/home/source/"
LOCAL_HOME = "/dav.php/calendars/phonebox/"
APPLE_PASSWORD = "fixture-apple-password"
BAIKAL_PASSWORD = "fixture-baikal-password"


def auth(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def response(href, props):
    return f"""<d:response><d:href>{escape(href)}</d:href><d:propstat>
    <d:prop>{props}</d:prop><d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat></d:response>"""


def calendars(hrefs):
    return [response(href, "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>")
            for href in hrefs]


def ics(*events):
    return ("\r\n".join(("BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Bridge fixture//EN",
                          *events, "END:VCALENDAR", ""))).encode()


def event(uid, summary, *, recurring=False, all_day=False, timezone=None):
    if all_day:
        date = "DTSTART;VALUE=DATE:20270105"
    elif timezone:
        date = f"DTSTART;TZID={timezone}:20270105T090000"
    else:
        date = "DTSTART:20270105T090000Z"
    recurrence = (
        "RRULE:FREQ=DAILY;COUNT=3\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\n"
        f"UID:{uid}\r\nDTSTAMP:20261128T000000Z\r\nRECURRENCE-ID:20270106T090000Z\r\n"
        "DTSTART:20270106T110000Z\r\nSUMMARY:Moved occurrence\r\n"
        if recurring else ""
    )
    return (f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:20261128T000000Z\r\n"
            f"{date}\r\nSUMMARY:{summary}\r\n{recurrence}END:VEVENT")


class Fixture:
    def __init__(self):
        self.records = {name: [] for name in ("bootstrap", "source", "local", "sink")}
        self.events = {}
        self.local = {}
        self.source_present = True
        self.principal = SHARD + "/principal/"
        self.home = SHARD + "/home/"
        self.collection = SHARD + SOURCE_CAL
        self.item_href = None
        self.meta_href = None
        self.redirects = {}
        self.disconnect = set()
        self.revision = 0

    def store(self, items, href, data):
        self.revision += 1
        items[href] = (data, f'"rev-{self.revision}"')
        return items[href][1]

    def handler(self, server):
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def __getattr__(self, name):
                if name.startswith("do_"):
                    return self.dispatch
                raise AttributeError(name)

            def send(self, status, body=b"", **headers):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                for name, value in headers.items():
                    self.send_header(name.replace("_", "-"), value)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def multi(self, *responses):
                body = (f'<d:multistatus xmlns:d="DAV:" xmlns:c="{CAL[1:-1]}">'
                        + "".join(responses) + "</d:multistatus>")
                self.send(207, body.encode(), Content_Type="application/xml")

            def dispatch(self):
                method = self.command
                path = urlsplit(self.path).path
                route = (server, method, path)
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                authorization = self.headers.get("Authorization")
                fixture.records[server].append((method, path, authorization, b"BEGIN:VCALENDAR" in body))
                if server == "sink":
                    self.send(502)
                    return
                expected = (auth("phonebox", BAIKAL_PASSWORD) if server == "local"
                            else auth("fixture@example.invalid", APPLE_PASSWORD))
                if authorization != expected:
                    self.send(401, WWW_Authenticate='Basic realm="fixture"')
                    return
                if route in fixture.disconnect:
                    fixture.disconnect.remove(route)
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if route in fixture.redirects:
                    self.send(307, Location=fixture.redirects[route])
                    return

                props = None
                if method in ("PROPFIND", "REPORT", "MKCOL"):
                    props = ET.fromstring(body)
                if server == "bootstrap":
                    if path not in ("/", "/redirected/") or method != "PROPFIND":
                        self.send(404)
                    elif props.find(f".//{DAV}current-user-principal") is not None:
                        principal = f"<d:current-user-principal><d:href>{escape(fixture.principal)}</d:href></d:current-user-principal>"
                        self.multi(response(path, principal))
                    else:
                        self.multi()
                elif server == "source":
                    self.source(path, method, props)
                else:
                    self.destination(path, method, props, body)

            def source(self, path, method, props):
                if path == "/principal/" and method == "PROPFIND":
                    home = f"<c:calendar-home-set><d:href>{escape(fixture.home)}</d:href></c:calendar-home-set>"
                    self.multi(response(path, home))
                elif path == "/home/" and method == "PROPFIND":
                    self.multi(*calendars([fixture.collection] if fixture.source_present else []))
                elif path == SOURCE_CAL and fixture.source_present and method == "PROPFIND":
                    href = fixture.meta_href or SHARD + path
                    self.multi(response(href, "<d:displayname>Personal</d:displayname>"))
                elif path == SOURCE_CAL and fixture.source_present and method == "REPORT":
                    self.items(fixture.events, props, fixture.item_href)
                else:
                    self.send(404)

            def destination(self, path, method, props, body):
                if path in ("/dav.php/", LOCAL_HOME) and method == "PROPFIND":
                    if props.find(f".//{CAL}calendar-home-set") is not None:
                        home = f"<c:calendar-home-set><d:href>{LOCAL_HOME}</d:href></c:calendar-home-set>"
                        self.multi(response(path, home))
                    elif props.find(f".//{DAV}current-user-principal") is not None:
                        self.multi(response(path, "<d:current-user-principal><d:href>/dav.php/</d:href></d:current-user-principal>"))
                    else:
                        self.multi(*calendars(BAIKAL + href for href in fixture.local))
                    return
                if not path.startswith(LOCAL_HOME):
                    self.send(404)
                    return
                name = path[len(LOCAL_HOME):].split("/", 1)[0]
                collection = f"{LOCAL_HOME}{name}/"
                if method == "MKCOL" and path.rstrip("/") == collection.rstrip("/"):
                    fixture.local[collection] = {}
                    self.send(201)
                    return
                if collection not in fixture.local:
                    self.send(404)
                    return
                items = fixture.local[collection]
                if method == "PROPFIND" and props.find(f".//{DAV}displayname") is not None:
                    self.multi(response(collection, f"<d:displayname>{name}</d:displayname>"))
                elif method in ("PROPFIND", "REPORT"):
                    self.items(items, props)
                elif method == "GET" and path == collection and self.path.endswith("?export"):
                    content = [data.decode().split("BEGIN:VEVENT", 1)[1].split("END:VCALENDAR")[0].rstrip()
                               for data, _ in items.values()]
                    self.send(200, ics(*("BEGIN:VEVENT" + item for item in content)),
                              Content_Type="text/calendar")
                elif method == "PUT":
                    etag = fixture.store(items, path, body)
                    self.send(201, ETag=etag)
                elif method == "DELETE" and path in items:
                    del items[path]
                    self.send(204)
                else:
                    self.send(404)

            def items(self, entries, props, bad_href=None):
                multiget = props.tag == CAL + "calendar-multiget"
                paths = {href.text for href in props.findall(DAV + "href")} if multiget else entries
                answers = []
                for href in paths:
                    data, etag = entries[href]
                    content = f"<c:calendar-data>{escape(data.decode())}</c:calendar-data>" if multiget else ""
                    answers.append(response(bad_href or href, f"<d:getetag>{etag}</d:getetag>"
                                            f"<d:getcontenttype>text/calendar</d:getcontenttype>{content}"))
                self.multi(*answers)

        return Handler


class SourceIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.tls.load_cert_chain(os.environ["SSL_CERT_FILE"], os.environ["FIXTURE_TLS_KEY"])
        cls.totals = Counter()

    @classmethod
    def tearDownClass(cls):
        print("Source HTTP methods (bootstrap + shard):", dict(sorted(cls.totals.items())), flush=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.dav = Fixture()
        for name, ip, port in (
            ("bootstrap", "127.0.0.2", 443), ("source", "127.0.0.3", 443),
            ("local", "127.0.0.4", 80), ("sink", "127.0.0.5", 443),
            ("sink", "127.0.0.2", 80), ("sink", "127.0.0.3", 80),
            ("sink", "127.0.0.5", 80),
        ):
            server = http.server.ThreadingHTTPServer((ip, port), self.dav.handler(name))
            if port == 443:
                server.socket = self.tls.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            self.addCleanup(thread.join)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

        self.feeds = root / "feeds"
        self.feeds.mkdir()
        self.status = root / "state"
        self.secrets = root / "secrets"
        self.secrets.mkdir()
        (self.secrets / "icloud-password").write_text(APPLE_PASSWORD)
        local_secret = self.secrets / "baikal-password"
        local_secret.write_text(BAIKAL_PASSWORD)
        config = root / "manual.ini"
        config.write_text((Path(__file__).with_name("config") / "vdirsyncer.example.ini").read_text()
                          .replace("/sync-state/", f"{self.status}/")
                          .replace("/run/bridge-secrets", str(self.secrets))
                          .replace("REPLACE_APPLE_ACCOUNT_EMAIL", "fixture@example.invalid")
                          .replace("REPLACE_ICLOUD_COLLECTION_ID", "source"))
        self.config = config
        for obj, values in (
            (bridge, dict(FEEDS=self.feeds, CONFIG=config, SECRET=self.secrets,
                          STATUS_PATH=f"{self.status}/", secret=bridge.secret)),
            (easy, dict(STATE=self.status, LOCAL=local_secret)),
        ):
            p = patch.multiple(obj, **values)
            p.start()
            self.addCleanup(p.stop)
        p = patch.dict(os.environ, ICLOUD_USERNAME="fixture@example.invalid",
                       ICLOUD_APP_PASSWORD=APPLE_PASSWORD, ICLOUD_CALENDARS='["Personal"]')
        p.start()
        self.addCleanup(p.stop)
        self.cli = []

    def tearDown(self):
        source = self.dav.records["bootstrap"] + self.dav.records["source"]
        methods = Counter(method for method, _, _, _ in source)
        self.totals.update(methods)
        self.assertLessEqual(set(methods), SOURCE_METHODS)
        self.assertTrue(all(header == auth("fixture@example.invalid", APPLE_PASSWORD) and not payload
                            for _, _, header, payload in source))
        self.assertTrue(all(header == auth("phonebox", BAIKAL_PASSWORD)
                            for _, _, header, _ in self.dav.records["local"]))
        self.assertEqual(self.dav.records["sink"], [])
        for result in self.cli:
            self.assertNotIn(APPLE_PASSWORD, result.stdout)
            self.assertNotIn(BAIKAL_PASSWORD, result.stdout)
            self.assertNotIn("BEGIN:VCALENDAR", result.stdout)

    def command(self, mode, command="sync"):
        # The bridge spawns the verified vdirsyncer CLI. Capture its output
        # and offer "yes" to manual discovery to detect the old source-creation prompt.
        run = subprocess.run

        def capture(argv, *, check, timeout, stdin):
            kwargs = {"input": "y\ny\n"} if stdin is None else {"stdin": stdin}
            result = run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         timeout=min(timeout or 60, 60), **kwargs)
            self.cli.append(result)
            result.check_returncode()
            return result

        with patch.object(bridge.subprocess, "run", side_effect=capture):
            if mode == "auto":
                easy.sync()
            elif mode == "cli":
                bridge.run_vdir([command, "mirror"])
            else:
                with patch.object(sys, "argv", ["bridge.py", "once" if command == "sync" else command]):
                    bridge.main()

    def seed(self, uid, summary, **kwargs):
        self.dav.store(self.dav.events, SOURCE_CAL + uid + ".ics", ics(event(uid, summary, **kwargs)))

    def lifecycle(self, mode):
        alias = easy.alias_for("source") if mode == "auto" else "personal"
        collection = LOCAL_HOME + alias + "/"
        if mode == "manual":
            self.dav.local[collection] = {}
        self.seed("recurring", "Recurring original", recurring=True)
        self.seed("all-day", "All day", all_day=True)
        self.seed("zone", "Timezone event", timezone="Australia/Sydney")
        self.dav.redirects["bootstrap", "PROPFIND", "/"] = "/redirected/"
        if mode == "manual":
            self.command(mode, "list")
            self.assertIn("Personal", self.cli[-1].stdout)
            self.command(mode, "discover")
        self.command(mode)
        feed = self.feeds / (alias + ".ics")
        initial = feed.read_bytes()
        self.assertIn(b"RRULE:FREQ=DAILY;COUNT=3", initial)
        self.assertIn(b"RECURRENCE-ID:20270106T090000Z", initial)
        self.assertIn(b"DTSTART;VALUE=DATE:20270105", initial)
        self.assertIn(b"SUMMARY:All day", initial)
        self.assertIn(b"DTSTART;TZID=Australia/Sydney:20270105T090000", initial)
        if mode == "auto":
            self.assertEqual(json.loads((self.feeds / "index.json").read_text()),
                             [{"name": "Personal", "file": alias + ".ics"}])
            self.assertTrue(any(record[0] == "MKCOL" for record in self.dav.records["local"]))

        local = self.dav.local[collection]
        recurring_href = next(href for href, (data, _) in local.items() if b"UID:recurring" in data)
        zone_href = next(href for href, (data, _) in local.items() if b"UID:zone" in data)
        self.dav.store(local, recurring_href, ics(event("recurring", "Local edit")))
        self.dav.store(local, collection + "local.ics", ics(event("local", "Local addition")))
        del local[zone_href]
        self.command(mode)
        # Upstream leaves local-only changes in the replica until a source change.
        self.assertIn(b"Local edit", feed.read_bytes())
        self.assertIn(b"Local addition", feed.read_bytes())
        self.assertIn(b"Recurring original", self.dav.events[SOURCE_CAL + "recurring.ics"][0])
        self.assertNotIn(SOURCE_CAL + "local.ics", self.dav.events)
        self.assertIn(SOURCE_CAL + "zone.ics", self.dav.events)

        self.seed("recurring", "Source wins conflict", recurring=True)
        self.seed("new", "Source addition")
        self.seed("zone", "Timezone changed", timezone="America/New_York")
        del self.dav.events[SOURCE_CAL + "all-day.ics"]
        self.dav.store(local, recurring_href, ics(event("recurring", "Conflicting local edit")))
        self.command(mode)
        last_good = feed.read_bytes()
        self.assertIn(b"Source wins conflict", last_good)
        self.assertIn(b"Source addition", last_good)
        self.assertIn(b"DTSTART;TZID=America/New_York:20270105T090000", last_good)
        self.assertNotIn(b"Conflicting local edit", last_good)
        self.assertNotIn(b"UID:all-day", last_good)

        snapshot = dict(local)
        self.dav.source_present = False
        if mode == "manual":
            with self.assertRaises(subprocess.CalledProcessError):
                self.command(mode, "discover")
            self.assertIn("Configured iCloud collection is missing", self.cli[-1].stdout)
            self.assertNotIn("Should vdirsyncer attempt to create it?", self.cli[-1].stdout)
            config = self.config.read_text()
            try:
                self.config.write_text(config.replace("[pair mirror]", '[pair mirror]\nimplicit = "create"'))
                with self.assertRaises(subprocess.CalledProcessError):
                    self.command("cli", "discover")
                self.assertIn("Configured iCloud collection is missing", self.cli[-1].stdout)
            finally:
                self.config.write_text(config)
            with self.assertRaises(subprocess.CalledProcessError):
                self.command(mode)
        else:
            with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
                self.command(mode)
        self.assertEqual(feed.read_bytes(), last_good)
        self.assertEqual(local, snapshot)
        self.dav.source_present = True

        # Rediscover again, and force one safe-method transport retry during sync.
        if mode == "manual":
            self.command(mode, "discover")
        self.dav.disconnect.add(("source", "REPORT", SOURCE_CAL))
        queries_before = sum(r[0] == "REPORT" for r in self.dav.records["source"])
        self.command(mode)
        self.assertEqual(sum(r[0] == "REPORT" for r in self.dav.records["source"]) - queries_before, 2)

        self.dav.events.clear()
        with self.assertRaises(subprocess.CalledProcessError):
            self.command(mode)
        self.assertIn("completely emptied", self.cli[-1].stdout)
        self.assertEqual(feed.read_bytes(), last_good)
        self.assertEqual(local, snapshot)
        methods = Counter(row[0] for row in self.dav.records["bootstrap"] + self.dav.records["source"])
        print(f"{mode} lifecycle source methods: {dict(sorted(methods.items()))}", flush=True)

    def test_automatic_lifecycle(self):
        self.lifecycle("auto")

    def test_manual_lifecycle(self):
        self.lifecycle("manual")

    def test_untrusted_discovery_links_and_redirects(self):
        cases = (
            ("principal", SINK + "/principal/"),
            ("home", SINK + "/home/"),
            ("collection", "//untrusted.invalid/collection/"),
            ("collection", OTHER_SHARD + "/collection/"),
            ("meta_href", SINK + "/metadata/"),
            ("redirect", SINK + "/redirect/"),
            ("redirect", OTHER_SHARD + "/redirect/"),
            ("redirect", "http://caldav.icloud.com/downgrade/"),
            ("redirect", "https://caldav.icloud.com:444/redirect/"),
        )
        for mode in ("auto", "manual"):
            for field, target in cases:
                with self.subTest(mode=mode, field=field, target=target):
                    if field == "redirect":
                        # First hop stays on the source. The second must be blocked.
                        with patch.dict(self.dav.redirects, {
                            ("bootstrap", "PROPFIND", "/"): "/redirected/",
                            ("bootstrap", "PROPFIND", "/redirected/"): target,
                        }):
                            self.assert_discovery_rejected(mode)
                    else:
                        with patch.object(self.dav, field, target):
                            self.assert_discovery_rejected(mode)

    def assert_discovery_rejected(self, mode):
        with self.assertRaises(DAVTransportError if mode == "auto" else subprocess.CalledProcessError):
            self.command(mode, "discover")
        if mode == "manual":
            self.assertRegex(self.cli[-1].stdout, r"(Cross-origin CalDAV link|CalDAV origin) rejected")
        self.assertEqual(self.dav.records["local"], [])
        self.assertEqual(list(self.feeds.iterdir()), [])

    def test_cached_urls_and_destination_write_redirect(self):
        self.dav.local[LOCAL_HOME + "personal/"] = {}
        self.seed("new", "Synthetic write body")
        self.command("manual", "discover")
        cache = self.status / "mirror.collections"
        original = cache.read_text()
        cached = json.loads(original)
        cached["collections"][0][1][0]["url"] = BAIKAL + "/unexpected/"
        cache.write_text(json.dumps(cached))
        with self.assertRaises(subprocess.CalledProcessError):
            self.command("manual")
        self.assertIn("Invalid discovery cache", self.cli[-1].stdout)
        cache.write_text(original)
        self.dav.item_href = SINK + "/dav-item.ics"
        with self.assertRaises(subprocess.CalledProcessError):
            self.command("manual")
        self.assertIn("CalDAV origin rejected", self.cli[-1].stdout)
        self.dav.item_href = None
        self.dav.redirects["local", "PUT", LOCAL_HOME + "personal/new.ics"] = SINK + "/upload"
        with self.assertRaises(subprocess.CalledProcessError):
            self.command("manual")
        self.assertIn("CalDAV origin rejected", self.cli[-1].stdout)
        self.assertTrue(any(method == "PUT" and payload for method, _, _, payload in self.dav.records["local"]))
        self.assertEqual(list(self.feeds.iterdir()), [])

    def test_manual_cache_rejects_untrusted_fields_on_both_sides(self):
        self.dav.local[LOCAL_HOME + "personal/"] = {}
        self.seed("cache", "Synthetic cache compatibility")
        # The baseline vdirsyncer 0.21.0 cache stored only these discovery deltas.
        pair = Config.from_filename_or_environment(str(self.config)).get_pair("mirror")
        original = json.dumps({
            "cache_key": _get_collections_cache_key(pair),
            "collections": [["personal", [
                {"collection": "source", "url": SHARD + SOURCE_CAL},
                {"collection": "personal", "url": BAIKAL + LOCAL_HOME + "personal/"},
            ]]],
        })
        self.status.mkdir()
        cache = self.status / "mirror.collections"
        cache.write_text(original)
        self.command("manual")
        item_state = {p.name: p.read_bytes() for p in self.status.glob("mirror/*.items")}
        self.assertTrue(item_state)
        output = (self.feeds / "personal.ics").read_bytes()
        self.assertIn(b"Synthetic cache compatibility", output)
        before = {name: list(rows) for name, rows in self.dav.records.items()}
        for side, other_role in enumerate(("baikal", "icloud")):
            invalid = {
                "instance_name": other_role, "type": "filesystem", "username": "unexpected",
                "password": "unexpected", "auth": "digest", "verify": False, "read_only": False,
                "collection": "unmapped", "url": SINK + "/unmapped/",
            }
            wrong_collection_url = (SHARD, BAIKAL)[side] + "/unmapped/"
            for field, value in [*invalid.items(), ("url", wrong_collection_url)]:
                with self.subTest(side=side, field=field):
                    cached = json.loads(original)
                    cached["collections"][0][1][side][field] = value
                    cache.write_text(json.dumps(cached))
                    with self.assertRaises(subprocess.CalledProcessError):
                        self.command("manual")
                    self.assertIn("Invalid discovery cache", self.cli[-1].stdout)
                    self.assertEqual(self.dav.records, before)
        self.assertEqual({p.name: p.read_bytes() for p in self.status.glob("mirror/*.items")}, item_state)
        self.assertEqual((self.feeds / "personal.ics").read_bytes(), output)
        cache.write_text(original)
        self.command("manual")

    def test_automatic_cache_rejects_untrusted_fields_before_sync(self):
        self.seed("cache", "Synthetic automatic cache")
        self.command("auto")
        cache = self.status / "mirror.collections"
        item_state = {p.name: p.read_bytes() for p in self.status.glob("mirror/*.items")}
        feeds = {p.name: p.read_bytes() for p in self.feeds.iterdir()}
        self.assertTrue(item_state)
        self.assertIn(f'{easy.alias_for("source")}.ics', feeds)
        run = bridge.run_vdir

        for side, other_role in enumerate(("baikal", "icloud")):
            with self.subTest(side=side):
                def alter_cache(args, *positional, **kwargs):
                    if args[0] != "sync":
                        return run(args, *positional, **kwargs)
                    cached = json.loads(cache.read_text())
                    cached["collections"][0][1][side]["instance_name"] = other_role
                    cache.write_text(json.dumps(cached))
                    before = {name: list(rows) for name, rows in self.dav.records.items()}
                    try:
                        return run(args, *positional, **kwargs)
                    finally:
                        self.assertEqual(self.dav.records, before)

                with patch.object(bridge, "run_vdir", side_effect=alter_cache):
                    with self.assertRaises(subprocess.CalledProcessError):
                        self.command("auto")
                self.assertIn("Invalid discovery cache", self.cli[-1].stdout)
                self.assertEqual({p.name: p.read_bytes() for p in self.status.glob("mirror/*.items")}, item_state)
                self.assertEqual({p.name: p.read_bytes() for p in self.feeds.iterdir()}, feeds)
        self.command("auto")

    def test_direct_transport_guards_before_io(self):
        async def exercise():
            async with aiohttp.TCPConnector() as connector:
                settings = dict(connector=connector, username="fixture@example.invalid", password=APPLE_PASSWORD)
                source = CalDAVStorage(instance_name="icloud", url=SHARD + SOURCE_CAL,
                                       read_only=False, **settings)
                for method in ("PUT", "DELETE", "MKCOL", "MKCALENDAR", "PATCH", "POST",
                               "PROPPATCH", "MOVE", "COPY", "LOCK", "UNLOCK", "CUSTOM"):
                    with self.subTest(method=method), self.assertRaisesRegex(DAVTransportError, "method rejected"):
                        await source.session.request(method, "", data=ics(event("test", "blocked")))
                with self.assertRaisesRegex(DAVTransportError, "Only Baïkal"):
                    await CalDAVStorage.create_collection("missing", instance_name="icloud",
                                                          url=BOOTSTRAP, **settings)
                for url in (BAIKAL, SINK, "http://caldav.icloud.com", "https://www.icloud.com",
                            "https://caldav.icloud.com.untrusted.invalid", SHARD + ":444",
                            "https://@caldav.icloud.com", "https://caldav.icloud.com:invalid"):
                    with self.subTest(url=url), self.assertRaises(DAVTransportError):
                        CalDAVStorage(instance_name="icloud", url=url, **settings)
                for url in (SHARD, SINK, "https://baikal", "http://baikal:8080"):
                    with self.subTest(url=url), self.assertRaises(DAVTransportError):
                        CalDAVStorage(instance_name="baikal", url=url, **settings)
        asyncio.run(exercise())
        self.assertTrue(all(not records for records in self.dav.records.values()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
