FROM bfren/baikal:baikal0.13.0-3.0.5@sha256:67e0d878cafac051014fbcf35318133e19ba1b6d6926e0bc63fc750e021e9922
USER root
RUN apk add --no-cache python3 py3-pip ca-certificates \
    && apk add --no-cache --virtual .python-build build-base python3-dev libffi-dev libxml2-dev libxslt-dev openssl-dev cargo \
    && apk add --no-cache libffi libxml2 libxslt \
    && python3 -m venv /opt/bridge-venv \
    && /opt/bridge-venv/bin/pip install --no-cache-dir 'vdirsyncer==0.21.0' \
    && /opt/bridge-venv/bin/vdirsyncer --version \
    && apk del .python-build
COPY dav_transport.py vdirsyncer-0.21.0.patch /opt/bridge/
RUN site=$(/opt/bridge-venv/bin/python -c 'import sysconfig; print(sysconfig.get_path("purelib"))') \
    && cd "$site" \
    && busybox patch -p1 -i /opt/bridge/vdirsyncer-0.21.0.patch \
    && cp /opt/bridge/dav_transport.py vdirsyncer/storage/bridge_transport.py \
    && /opt/bridge-venv/bin/python -c 'from vdirsyncer.storage.dav import BridgeCalDAVSession'
COPY bridge.py easy.py /opt/bridge/
COPY LICENSE THIRD_PARTY_NOTICES.md /opt/bridge/licenses/
COPY licenses/vdirsyncer.txt /opt/bridge/licenses/vdirsyncer.txt
# Retain upstream Baikal entrypoint for the baikal service.
