# Stage 1: Compile supercronic, the cron daemon of the ``cron`` sidecar (Refs #794)
# It runs in the foreground, logs to stdout/stderr, ends cleanly on SIGTERM and
# needs no setuid. Built here instead of downloaded, because the vendor binaries
# carry the Go standard library of their release day (Refs #3379).
# To raise the version, set both pins; checksum of the source archive:
#   curl -fsSL https://codeload.github.com/aptible/supercronic/tar.gz/refs/tags/<version> | sha256sum
# go.sum inside the archive pins the Go modules; ``go build`` checks them.
# The stage compiles on the build platform for the target platform, without
# emulation. The classic builder sets none of the platform variables: ``linux``
# then selects the host and Go compiles for it. That builder also ignores
# ``ADD --checksum`` silently, hence the explicit check.
FROM --platform=${BUILDPLATFORM:-linux} golang:1.27.5-alpine3.25@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS supercronic
ARG TARGETOS
ARG TARGETARCH
ENV SUPERCRONIC_VERSION=v0.2.52
ENV SUPERCRONIC_SHA256=09b7111d0dbd9c468bffec56602576eca7b1629d78884ba7a8c20791cdbd0da6
WORKDIR /src
RUN wget -q -O /tmp/supercronic.tar.gz "https://codeload.github.com/aptible/supercronic/tar.gz/refs/tags/${SUPERCRONIC_VERSION}" \
    && echo "${SUPERCRONIC_SHA256}  /tmp/supercronic.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/supercronic.tar.gz --strip-components=1 \
    && CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" \
        go build -trimpath -ldflags "-X main.Version=${SUPERCRONIC_VERSION}" -o /out/supercronic .
# License texts of the compiled modules, for the final image. The build stops at a module without one.
# /src is the source archive with the license of supercronic itself.
COPY scripts/collect-go-licenses.sh /usr/local/bin/
RUN sh /usr/local/bin/collect-go-licenses.sh /out/supercronic /out/licenses /src "$SUPERCRONIC_VERSION"

# Stage 2: Compile Caddy, the reverse proxy of the ``caddy`` service (Refs #3593)
# The vendor image carries the Go standard library and the modules of its release day.
# ``deploy/caddy`` is the same small main module the vendor builds its releases from. go.mod
# names every version, go.sum the checksum of every module; ``-mod=readonly`` stops the build
# instead of choosing or adding one. Tags and flags are those of the vendor. As a module
# Caddy shows its version (``caddy version``) and the image scan finds its advisories.
# The program gets no file capability: every service of this image can start it, and it must
# not bring a right into one that has none. ``caddy`` gets its right in the compose file.
# To raise it, in deploy/caddy with the Go version of the stage:
#   go get github.com/caddyserver/caddy/v2@<version> && go mod tidy
# Modules raised above the version Caddy asks for (golang.org/x/net, klauspost/compress)
# stay raised. The ``go`` line in go.mod names the oldest compiler that may build it.
FROM --platform=${BUILDPLATFORM:-linux} golang:1.27.5-alpine3.25@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS caddy
ARG TARGETOS
ARG TARGETARCH
WORKDIR /src
COPY deploy/caddy/go.mod deploy/caddy/go.sum deploy/caddy/main.go ./
RUN CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" \
        go build -mod=readonly -trimpath -tags nobadger,nomysql,nopgx -ldflags "-s -w" -o /out/caddy .
# As for supercronic; Caddy itself is one of the modules.
COPY scripts/collect-go-licenses.sh /usr/local/bin/
RUN sh /usr/local/bin/collect-go-licenses.sh /out/caddy /out/licenses

# Stage 3: Build Python wheels
# Base-Images per Digest gepinnt (Refs #1373): der Tag bleibt lesbar, der
# @sha256 friert die Manifest-Liste (multi-arch) ein — ein umgehaengtes Tag
# (Index-/Registry-MITM) kann so keinen anderen Inhalt unterschieben.
# Bump: `docker buildx imagetools inspect <image>` -> .Manifest.Digest.
FROM python:3.15-slim@sha256:65a65fc7b30b06cb6df4930fd4650697cb23f4c2698ab81fc87e4b031bc36928 AS builder
WORKDIR /build
COPY requirements.txt .
# --require-hashes verifiziert JEDES von PyPI geladene Artefakt gegen die
# in requirements.txt (pip-compile --generate-hashes) gepinnten sha256-Hashes.
# Hier — am Download/Wheel-Bau — sitzt die Integritaetsgarantie der App-Deps.
RUN pip wheel --no-cache-dir --require-hashes --wheel-dir /build/wheels -r requirements.txt

# Stage 4: Compile Tailwind CSS
FROM node:26-alpine@sha256:233761595746769ebfdb6090f44fc7cdf818ae0ce62d2b37e0367723b9823e36 AS node
WORKDIR /build
COPY package.json package-lock.json tailwind.config.js ./
COPY src/templates/ src/templates/
COPY src/core/ src/core/
# Per JavaScript erzeugte Elemente (Hinweis-Toasts, Offline-Ansichten) tragen
# Klassen, die nur in src/static/js/ stehen — ohne diese Quellen fehlen sie
# in der ausgelieferten styles.css (Refs #2387).
COPY src/static/js/ src/static/js/
COPY src/static/css/input.css src/static/css/input.css
RUN npm ci && npx @tailwindcss/cli -i src/static/css/input.css -o src/static/css/styles.css --minify

# Stage 5: Runtime
FROM python:3.15-slim@sha256:65a65fc7b30b06cb6df4930fd4650697cb23f4c2698ab81fc87e4b031bc36928 AS final

# WeasyPrint + libmagic (file-upload magic-bytes validation, Refs #610) system dependencies
# libharfbuzz-subset0: von WeasyPrint >= 70 beim Import geladen (Font-Subsetting);
# ohne das Paket DeprecationWarning, kuenftige Versionen setzen es voraus.
#
# Debian updates released between the digest pin above and the build, security
# fixes included, are applied with ``apt-get upgrade``: the pinned base is a
# snapshot, and the app image gate blocks every finding that has a published fix. ``upgrade`` never
# installs new packages. The lists are deleted again in the same layer.
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
    libpango-1.0-0 libpangocairo-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
    libcairo2 libgdk-pixbuf-2.0-0 libffi-dev \
    libglib2.0-0 shared-mime-info \
    fontconfig fonts-dejavu-core \
    libmagic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python packages from wheels
# --no-index + --no-deps: es wird AUSSCHLIESSLICH aus dem lokalen Wheel-Ordner
# installiert (kein PyPI-Zugriff mehr). Kein erneutes --require-hashes hier, weil
# lokal aus sdists gebaute Wheels andere sha256-Hashes haben als die PyPI-Artefakte;
# die Hash-Pruefung ist bereits im Builder (pip wheel --require-hashes) erfolgt.
# Der Wheel-Ordner enthaelt die vollstaendige transitive Huelle, daher ist
# --no-deps korrekt und schliesst jeden Netzwerk-Fallback aus. Refs #1373.
COPY --from=builder /build/wheels /tmp/wheels
# pip is removed afterwards: nothing in the running container installs packages
# (entrypoint, compose services and ops scripts call python/manage.py only), and
# the copies vendored inside pip would otherwise ship as scanner findings.
RUN pip install --no-cache-dir --no-index --no-deps /tmp/wheels/* && rm -rf /tmp/wheels \
    && pip uninstall -y pip

# Only the ``cron`` sidecar starts supercronic. For the web container it is about
# 16 MB of dead weight, but a second image would cost more in operation and
# release work than the space is worth (Refs #794).
COPY --from=supercronic /out/supercronic /usr/local/bin/supercronic

# Only the ``caddy`` service starts Caddy, about 50 MB, for the same reason in this image (Refs #3593).
COPY --from=caddy /out/caddy /usr/local/bin/caddy

# License texts of the two programs, of their Go modules and of Go, about 1 MB (Refs #3593).
COPY --from=supercronic /out/licenses/ /usr/share/licenses/
COPY --from=caddy /out/licenses/ /usr/share/licenses/

# Copy application code
COPY src/ ./

# pyproject.toml fuer die Versionsanzeige (Refs #1504): health.py liest
# ``BASE_DIR.parent/pyproject.toml`` fuer die SemVer-Anzeige im Footer und
# im System-Health-Dashboard. BASE_DIR liegt hier (WORKDIR /app, src/
# unmittelbar hineinkopiert) auf /app, also .parent == / -- Zielpfad muss
# exakt /pyproject.toml sein, sonst FileNotFoundError-Fallback auf den
# APP_VERSION-ENV-Wert (samt ERROR-Log-Rauschen vor Refs #1504).
COPY pyproject.toml /pyproject.toml

# Copy compiled Tailwind CSS. Die zweite Ablage ausserhalb /app bleibt auch
# dann sichtbar, wenn die Dev-Compose den Quellbaum auf /app bind-mountet. Der
# Dev-Start kopiert dieses Artefakt in den gemounteten Baum (Refs #1977).
COPY --from=node /build/src/static/css/styles.css /opt/anlaufstelle/static/css/styles.css
RUN mkdir -p static/css && cp /opt/anlaufstelle/static/css/styles.css static/css/styles.css

# App version (set at build time, exposed via /health/)
ARG APP_VERSION=dev
ENV APP_VERSION=$APP_VERSION

# Collect static files (needs a dummy secret key)
ARG DJANGO_SECRET_KEY=build-only-placeholder
ENV DJANGO_SETTINGS_MODULE=anlaufstelle.settings.prod
RUN DJANGO_SECRET_KEY=$DJANGO_SECRET_KEY python manage.py collectstatic --noinput
ENV DJANGO_SECRET_KEY=

COPY docker-entrypoint.sh /app/docker-entrypoint.sh
COPY docker-migrate.sh /app/docker-migrate.sh
RUN chmod +x /app/docker-entrypoint.sh /app/docker-migrate.sh

RUN adduser --disabled-password --gecos '' --uid 1000 appuser && chown -R appuser:appuser /app

# Named volumes inherit their mount target's initial content and ownership.
# Compose mounts /data read-only in web and read-write in maintenance (Refs #2527).
# Prepare separate roots; web uploads remain writable under /media/media.
RUN mkdir -p /media/media /data && chown -R appuser:appuser /media /data

USER appuser

EXPOSE 8000

# Healthcheck gegen /health/ — 30s Intervall, 5s Timeout, 10s Grace für
# Startup. Für Deployments ohne docker-compose (plain docker run, k8s
# etc.), wo der Compose-Healthcheck nicht greift. Refs #654.
#
# Refs #798 (C-30): wir lesen jetzt zusaetzlich den JSON-``status``-Schluessel.
# Bei ``status=degraded`` (z.B. ClamAV ausgefallen) liefert /health/ HTTP 200,
# damit Last-Balancer den Pod nicht direkt rauswerfen — der Container-Healthcheck
# soll das aber trotzdem als ungesund markieren, damit Operator-Tooling
# (k8s, eigene Orchestrierung) den Vorfall sieht.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request, json, sys; \
body = urllib.request.urlopen('http://localhost:8000/health/', timeout=5).read(); \
sys.exit(0 if json.loads(body).get('status') == 'ok' else 1)" || exit 1

ENTRYPOINT ["/app/docker-entrypoint.sh"]
