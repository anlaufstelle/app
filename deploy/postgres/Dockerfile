# Recipe of a PostgreSQL image whose gosu is compiled with a current Go. The compose files pin the upstream image.
# The first stage works like the supercronic stage of the main Dockerfile: compiled on the build platform for the
# target platform, and also buildable with the classic builder. That one sets no platform variables (``linux`` then
# selects the host) and ignores ``ADD --checksum`` silently, hence the explicit check.
FROM --platform=${BUILDPLATFORM:-linux} golang:1.27.5-alpine3.25@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS gosu
ARG TARGETOS
ARG TARGETARCH
ENV GOSU_VERSION=1.20
ENV GOSU_SHA256=207a2045e890d3ca3326027c5f585733085960b401a49dbc00e3bb628c054cf8
WORKDIR /src
RUN wget -q -O /tmp/gosu.tar.gz "https://codeload.github.com/tianon/gosu/tar.gz/refs/tags/${GOSU_VERSION}" \
    && echo "${GOSU_SHA256}  /tmp/gosu.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/gosu.tar.gz --strip-components=1 \
    && CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -trimpath -o /out/gosu .

FROM postgres:18.7-alpine3.25@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5
COPY --from=gosu /out/gosu /usr/local/bin/gosu
