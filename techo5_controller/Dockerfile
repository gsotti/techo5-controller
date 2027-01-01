FROM ghcr.io/home-assistant/base-debian:trixie

# The techo5-controller commit to package: one already pushed to GitHub, and at least the one that added
# FRAME_ANCESTORS. To update: change this, then raise "version" in config.yaml (see docs/home-assistant-app.md).
ARG TECHO5CTL_COMMIT=11a47301ada970a8ef02928a5b1e821136dc3251

ENV TECHO5CTL_VERSION=${TECHO5CTL_COMMIT} \
    PG_BIN=/usr/lib/postgresql/17/bin \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    S6_SERVICES_GRACETIME=25000

# PostgreSQL and Python. The package's automatic database is turned off: ours lives in /data.
RUN apt-get update \
    && mkdir -p /etc/postgresql-common \
    && echo "create_main_cluster = false" > /etc/postgresql-common/createcluster.conf \
    && apt-get install -y --no-install-recommends \
        -o Dpkg::Options::=--force-confold \
        postgresql-17 python3 python3-venv \
    && rm -rf /var/lib/apt/lists/*

# The controller itself. The sidebar page needs FRAME_ANCESTORS (older commits refuse every frame).
RUN test -n "${TECHO5CTL_COMMIT}" || { echo "TECHO5CTL_COMMIT is not set" >&2; exit 1; }; \
    mkdir -p /app \
    && curl -fsSL "https://github.com/gsotti/techo5-controller/archive/${TECHO5CTL_COMMIT}.tar.gz" \
        | tar -xz -C /app --strip-components=1 --wildcards \
            '*/techo5ctl' '*/requirements.txt' '*/LICENSE' '*/NOTICE' \
    && grep -q FRAME_ANCESTORS /app/techo5ctl/app.py \
    || { echo "techo5-controller ${TECHO5CTL_COMMIT} is too old for this app" >&2; exit 1; }

COPY constraints.txt /app/constraints.txt
RUN python3 -m venv /app/venv \
    && /app/venv/bin/pip install --no-cache-dir --only-binary=:all: \
        -r /app/requirements.txt -c /app/constraints.txt \
    && useradd --system --home-dir /app --shell /usr/sbin/nologin techo5

COPY rootfs /
RUN chmod a+x /etc/cont-init.d/* /etc/services.d/*/run /etc/services.d/*/finish

ARG BUILD_VERSION
ARG BUILD_ARCH
LABEL \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.type="app" \
    io.hass.arch="${BUILD_ARCH}"
