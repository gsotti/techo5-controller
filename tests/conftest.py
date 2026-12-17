import os

import psycopg
import pytest
from psycopg import sql as pgsql

from techo5ctl.db import conninfo_from_env
from tests import helpers_core


def pytest_configure(config):
    try:
        info = conninfo_from_env(os.environ)
        psycopg.connect(**{**info, "connect_timeout": 3}).close()
    except Exception as e:  # noqa: BLE001
        raise pytest.UsageError(
            f"tests need a Postgres ({e}).\n"
            "  docker run -d --name techo5-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:17-alpine\n"
            "  export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55432 POSTGRES_DB=postgres "
            "POSTGRES_USER=postgres POSTGRES_PASSWORD=test")


@pytest.fixture(autouse=True)
def _drop_test_schemas():
    yield
    dbs, helpers_core.OPEN[:] = list(helpers_core.OPEN), []
    for db in dbs:
        db.close()
        with psycopg.connect(**db.conninfo, autocommit=True) as c:
            c.execute(pgsql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(pgsql.Identifier(db.schema)))
