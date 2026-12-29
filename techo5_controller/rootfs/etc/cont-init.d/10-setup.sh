#!/command/with-contenv bash
# Prepare /data on each start, and create the database files on the first one.
set -euo pipefail

PGDATA=/data/postgres
IMAGE_MAJOR=$("${PG_BIN}/postgres" --version | sed -E 's/[^0-9]*([0-9]+).*/\1/')

install -d -o techo5 -g techo5 -m 0700 /data/techo5
chown -R techo5:techo5 /data/techo5
install -d -o postgres -g postgres -m 0755 /run/postgresql

if [[ ! -s "${PGDATA}/PG_VERSION" ]]; then
    echo "First start: creating the database"
    # Build it beside the final path, so an interrupted first start is retried cleanly.
    rm -rf "${PGDATA}.new"
    install -d -o postgres -g postgres -m 0700 "${PGDATA}.new"
    cd /
    s6-setuidgid postgres "${PG_BIN}/initdb" -D "${PGDATA}.new" \
        --encoding=UTF8 --locale=C --auth-local=peer --auth-host=reject >/dev/null
    mv -T "${PGDATA}.new" "${PGDATA}"
fi

DATA_MAJOR=$(cat "${PGDATA}/PG_VERSION")
if [[ "${DATA_MAJOR}" != "${IMAGE_MAJOR}" ]]; then
    echo "ERROR: the database was made by PostgreSQL ${DATA_MAJOR}, but this version has ${IMAGE_MAJOR}." >&2
    echo "Nothing was changed. Go back to the previous version of this app." >&2
    exit 1
fi

# After a restore the owner can differ. A leftover pid file is always stale here.
chown -R postgres:postgres "${PGDATA}"
chmod 0700 "${PGDATA}"
rm -f "${PGDATA}/postmaster.pid"
