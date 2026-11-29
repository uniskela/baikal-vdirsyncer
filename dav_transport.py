"""Credential routing for the bridge's two CalDAV storages."""

import re
from urllib.parse import urlsplit

import aiohttp
from yarl import URL


SOURCE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PROPFIND", "REPORT"})
APPLE_BOOTSTRAP = "caldav.icloud.com"
APPLE_SHARD = re.compile(r"p[0-9]+-caldav\.icloud\.com")
REDIRECTS = frozenset({301, 302, 307, 308})


class DAVTransportError(RuntimeError):
    """Policy violations must escape vdirsyncer's discovery fallbacks."""


def parse_url(value):
    if not value or "\\" in value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise DAVTransportError("Invalid CalDAV URL")
    try:
        url = URL(value)
        if "@" in urlsplit(value).netloc or url.fragment:
            raise DAVTransportError("Invalid CalDAV URL")
        if url.scheme and not url.is_absolute():
            raise DAVTransportError("Invalid CalDAV URL")
        return url
    except (ValueError, UnicodeError):
        raise DAVTransportError("Invalid CalDAV URL") from None


class BridgeDAVTransport:
    """CalDAV-only mixin for vdirsyncer 0.21.0's DAVSession."""

    @classmethod
    def init_and_remaining_args(cls, **kwargs):
        session, remaining = super().init_and_remaining_args(**kwargs)
        remaining["instance_name"] = kwargs["instance_name"]
        return session, remaining

    def __init__(self, url, username="", password="", auth=None, *, connector,
                 instance_name=None):
        self._role = instance_name
        url = self._allowed_url(parse_url(url))
        super().__init__(str(url), username=username, password=password, auth=auth,
                         connector=connector)

    def _allowed_url(self, url):
        try:
            if self._role == "icloud":
                host = url.raw_host or ""
                if url.scheme == "https" and url.port == 443 and (
                    host == APPLE_BOOTSTRAP or APPLE_SHARD.fullmatch(host)
                ):
                    return url
            elif self._role == "baikal":
                if url.scheme == "http" and url.raw_host == "baikal" and url.port == 80:
                    return url
        except ValueError:
            pass
        raise DAVTransportError("CalDAV origin rejected for this storage")

    def resolve_href(self, base, href, *, discovery=True):
        base = self._allowed_url(parse_url(base))
        target = self._allowed_url(base.join(parse_url(href)))
        if base.origin() == target.origin():
            return str(target)
        # Apple's discovery host can delegate to an approved calendar shard.
        if discovery and base.raw_host == APPLE_BOOTSTRAP and APPLE_SHARD.fullmatch(target.raw_host):
            return str(target)
        raise DAVTransportError("Cross-origin CalDAV link rejected")

    @property
    def _session(self):
        return aiohttp.ClientSession(connector=self.connector, connector_owner=False,
                                     trust_env=False)

    async def request(self, method, path, *, headers=None, data=b""):
        if self._role == "icloud" and method not in SOURCE_METHODS:
            raise DAVTransportError("HTTP method rejected for read-only iCloud")
        url = self.resolve_href(self.url, path or self.url)
        for _ in range(6):
            response = await super().request(method, url, allow_redirects=False,
                                             headers=dict(headers or {}), data=data)
            if not 300 <= response.status < 400:
                return response
            location = response.headers.get("Location")
            response.release()
            if response.status not in REDIRECTS or not location:
                raise DAVTransportError("Unsupported CalDAV redirect")
            url = self.resolve_href(url, location, discovery=False)
        raise DAVTransportError("Too many CalDAV redirects")
