#!/bin/sh
# Run synthetic endpoints inside the image without an external network or published ports.
set -eu
fixtures=$(mktemp -d)
trap 'rm -rf "$fixtures"' EXIT
openssl req -x509 -nodes -newkey rsa:2048 -days 2 -subj '/CN=caldav.icloud.com' \
  -addext 'subjectAltName=DNS:caldav.icloud.com,DNS:p01-caldav.icloud.com,DNS:p02-caldav.icloud.com,DNS:untrusted.invalid' \
  -keyout "$fixtures/key.pem" -out "$fixtures/cert.pem" > /dev/null 2>&1
docker run --rm --network none \
  --add-host caldav.icloud.com:127.0.0.2 \
  --add-host p01-caldav.icloud.com:127.0.0.3 \
  --add-host p02-caldav.icloud.com:127.0.0.5 \
  --add-host baikal:127.0.0.4 \
  --add-host untrusted.invalid:127.0.0.5 \
  -e PYTHONPATH=/opt/bridge -e SSL_CERT_FILE=/fixtures/cert.pem -e FIXTURE_TLS_KEY=/fixtures/key.pem \
  -v "$fixtures:/fixtures:ro" \
  -v "$PWD/source_integration.py:/tests/source_integration.py:ro" \
  -v "$PWD/config/vdirsyncer.example.ini:/tests/config/vdirsyncer.example.ini:ro" \
  --entrypoint /opt/bridge-venv/bin/python "$1" -B /tests/source_integration.py
