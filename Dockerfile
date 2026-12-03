# syntax=docker/dockerfile:1.22.0@sha256:4a43a54dd1fedceb30ba47e76cfcf2b47304f4161c0caeac2db1c61804ea3c91
FROM bfren/baikal:baikal0.13.0-3.0.5@sha256:67e0d878cafac051014fbcf35318133e19ba1b6d6926e0bc63fc750e021e9922 AS baikal

FROM --platform=$BUILDPLATFORM composer:2.11.3@sha256:5b2137f112f939a92788ceb5e55f54859d9dbf467a44037cf7760bdda949f365 AS build-tools

FROM build-tools AS php-deps
WORKDIR /build
COPY --from=baikal /etc/bf/src/baikal/vendor/ ./vendor/
COPY build/composer.json build/composer.lock ./
ADD --checksum=sha256:5968e6a2662df5b0f5850bc60aa19a65ab08ad4882307a2e4053e1e651f37031 https://codeload.github.com/twigphp/Twig/legacy.zip/6f6ec372231b53d1d564567a78beb8844cafa132 /cache/files/twig/twig/4aa03d8807a87c43b16f38727d9468219d8a808b.zip
ADD --checksum=sha256:34b865c1c0cf8251163caba0756af3074ffaccb65eea802219a121b66d6e4614 https://codeload.github.com/symfony/yaml/legacy.zip/539dd469c25466d7225d6cadac1795201c9cf454 /cache/files/symfony/yaml/993d81c4bef9a2dde11b7ac574b63cba2b3c2778.zip
# Baikal ships these two packages' assets under html/res and omits their vendor directories.
RUN --network=none mkdir vendor/fortawesome/font-awesome vendor/twbs/bootstrap \
    && COMPOSER_CACHE_DIR=/cache COMPOSER_DISABLE_NETWORK=1 \
       composer install --no-dev --no-plugins --no-scripts --no-interaction --prefer-dist \
    && rmdir vendor/fortawesome/font-awesome vendor/twbs/bootstrap

FROM build-tools AS apk-inputs
ARG TARGETARCH
ARG TARGETVARIANT
RUN --mount=type=bind,source=build,target=/locks \
    set -eu; \
    case "$TARGETARCH/$TARGETVARIANT" in \
        amd64/) arch=x86_64 ;; \
        arm64/|arm64/v8) arch=aarch64 ;; \
        arm/v7) arch=armv7 ;; \
        *) echo "No locked Alpine packages for $TARGETARCH/$TARGETVARIANT" >&2; exit 1 ;; \
    esac; \
    lock="/locks/alpine-$arch.sha256"; \
    mkdir /apks; \
    cd /apks; \
    while read -r digest file; do \
        curl --fail --silent --show-error --location --remote-name "https://dl-cdn.alpinelinux.org/alpine/v3.24/main/$arch/$file"; \
    done < "$lock"; \
    sha256sum -c "$lock"

FROM baikal AS runtime
USER root
RUN --network=none --mount=type=bind,from=apk-inputs,source=/apks,target=/apks \
    apk --no-network --no-cache --repositories-file /dev/null add /apks/*.apk \
    && ln -sf /command/s6-envdir /usr/bin/envdir \
    && rm -r /usr/lib/python3.14/ensurepip \
    && sed -i '\|/alpine/edge/|d' /etc/apk/repositories \
    && addgroup -g 10001 bridge \
    && adduser -D -H -u 10001 -G bridge bridge

FROM runtime AS python-deps
ADD --checksum=sha256:f3b60b20ffaadd4415ed7957212a38ac63fa4c5fa375bd0f4a797777940fad13 https://files.pythonhosted.org/packages/07/25/ee8c38ae72d66b844ce8eb9711ba905dba21ca1a8a0c960057c41cd23337/pip-26.3-py3-none-any.whl /tmp/pip.whl
RUN --mount=type=bind,source=build,target=/locks \
    python3 -m venv --without-pip /opt/bridge-venv \
    && unzip -q /tmp/pip.whl -d /tmp/pip \
    && PYTHONPATH=/tmp/pip PIP_CONFIG_FILE=/dev/null /opt/bridge-venv/bin/python -B -m pip install \
        --no-index --only-binary=:all: --require-hashes --no-compile --no-cache-dir \
        -r /locks/python-runtime.lock -r "/locks/python-$(apk --print-arch).lock"

FROM runtime
RUN --network=none --mount=type=bind,from=php-deps,source=/build/vendor,target=/vendor \
    rm -rf /etc/bf/src/baikal/vendor \
    && cp -a /vendor /etc/bf/src/baikal/vendor \
    && chown -R www:www /etc/bf/src/baikal/vendor \
    && find /etc/bf/src/baikal/vendor -type d -exec chmod 0500 {} + \
    && find /etc/bf/src/baikal/vendor -type f -exec chmod 0400 {} +
COPY --from=python-deps /opt/bridge-venv /opt/bridge-venv
COPY bridge.py easy.py dav_transport.py runtime_security.py vdirsyncer-0.21.0.patch /opt/bridge/
RUN --network=none site=$(/opt/bridge-venv/bin/python -c 'import sysconfig; print(sysconfig.get_path("purelib"))') \
    && cd "$site" \
    && patch -p1 -i /opt/bridge/vdirsyncer-0.21.0.patch \
    && cp /opt/bridge/dav_transport.py vdirsyncer/storage/bridge_transport.py \
    && /opt/bridge-venv/bin/python -IB /opt/bridge/bridge.py _vdir --version
COPY LICENSE THIRD_PARTY_NOTICES.md /opt/bridge/licenses/
COPY licenses/vdirsyncer.txt /opt/bridge/licenses/vdirsyncer.txt
# Retain upstream Baikal entrypoint for the baikal service.
# Compose starts sync/feed as uid/gid 10001; setup (root) repairs volume ownership
# for upgrades from earlier root-owned deployments.
