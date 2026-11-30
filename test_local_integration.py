"""CI-only local feed/DAV test. Uses synthetic data and no Apple credentials."""
import base64
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.request

def request(url, method='GET', data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, r.read(), r.headers

def expect_error(code, url, method='GET'):
    try:
        request(url, method)
    except urllib.error.HTTPError as e:
        assert e.code == code, (e.code, code)
    else:
        raise AssertionError('Expected HTTP rejection')

def seed():
    import bridge
    password = Path('/local-secrets/baikal-password').read_text().strip()
    auth = {'Authorization': 'Basic ' + base64.b64encode(('phonebox:'+password).encode()).decode()}
    base = 'http://baikal/dav.php/calendars/phonebox/'
    for _ in range(60):
        try:
            status, _, _ = request(base, 'PROPFIND', headers={**auth,'Depth':'0'})
            assert status == 207
            break
        except (OSError, AssertionError):
            time.sleep(2)
    else:
        raise RuntimeError('Baikal DAV did not become ready')
    status, page, _ = request('http://baikal/admin/')
    assert status == 200 and b'Web Admin' in page and b'type="password"' in page
    uri = base + 'ci-test/'
    body = b'<?xml version="1.0"?><C:mkcalendar xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:D="DAV:"><D:set><D:prop><D:displayname>CI test</D:displayname></D:prop></D:set></C:mkcalendar>'
    request(uri, 'MKCALENDAR', body, {**auth,'Content-Type':'application/xml'})
    event = b'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Bridge CI//EN\r\nBEGIN:VEVENT\r\nUID:ci-test@example.invalid\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20270101T010000Z\r\nDTEND:20270101T020000Z\r\nSUMMARY:Synthetic CI event\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n'
    request(uri+'event.ics','PUT',event,{**auth,'Content-Type':'text/calendar'})
    bridge.secret = lambda _: password
    bridge.publish([['ci-test','synthetic','ci-test']])
    (bridge.FEEDS/'index.json').write_text(json.dumps([{'name':'CI test','file':'ci-test.ics'}]))

def verify():
    token = os.environ['CI_FEED_TOKEN']
    base = 'http://127.0.0.1:8090/ical/'
    url = base + token + '/'
    for _ in range(20):
        try:
            status, data, headers = request(url+'index.json')
            break
        except OSError:
            time.sleep(1)
    else:
        raise RuntimeError('Feed unavailable')
    assert status == 200 and json.loads(data)[0]['file'] == 'ci-test.ics'
    status, data, headers = request(url+'ci-test.ics')
    assert status == 200 and b'Synthetic CI event' in data
    assert headers.get_content_type() == 'text/calendar'
    assert headers['Cache-Control'] == 'private, no-store'
    assert request(url+'ci-test.ics','HEAD')[1] == b''
    expect_error(404, base+'A'*43+'/ci-test.ics')
    expect_error(404, base+'A'*43+'/index.json')
    expect_error(404, url+'../index.json')
    expect_error(501, url+'ci-test.ics','PUT')

if __name__ == '__main__':
    import sys
    {'seed':seed,'verify':verify}[sys.argv[1]]()
