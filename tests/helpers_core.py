"""Shared builders for the core tests (named so it cannot clash with other workers' conftest)."""
import os
import uuid

import psycopg
from psycopg import sql as pgsql

from techo5ctl import catalog
from techo5ctl.db import Database, conninfo_from_env

# Tests run against a real Postgres: POSTGRES_HOST/_PORT/_DB/_USER/_PASSWORD, as for the app.
# Each database gets its own schema, dropped after the test (see conftest.py).
OPEN: list[Database] = []


def new_db(tmp_path=None) -> Database:
    info = conninfo_from_env(os.environ)
    schema = "t_" + uuid.uuid4().hex[:12]
    with psycopg.connect(**info, autocommit=True) as c:
        c.execute(pgsql.SQL("CREATE SCHEMA {}").format(pgsql.Identifier(schema)))
    db = Database(info, schema)
    OPEN.append(db)
    return db

PSK = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="  # 32 bytes, base64


def ent(key, kind="switch", **kw):
    return {"key": key, "kind": kind, "name": key.replace("_", " ").title(), "icon": None,
            "entity_category": None, "min": None, "max": None, "step": None, "unit": None,
            "options": None, "mode": None, "max_length": None, **kw}


ENTITIES = [
    ent("speaker_volume", "number", min=0, max=100, step=1),
    ent("night_mode", "switch"),
    ent("wake_word", "select", options=["okay_nabu", "hey_jarvis"]),
    ent("device_label", "text", max_length=10),
    ent("mic_mute", "switch"),
    ent("restart", "button"),
]


def make_db(tmp_path) -> Database:
    db = new_db()
    catalog.upsert_from_entities(db, "cannoli", ENTITIES)
    # biscuit lacks 'hey_jarvis' and the label
    biscuit = [e for e in ENTITIES if e["key"] != "device_label"]
    biscuit[2] = ent("wake_word", "select", options=["okay_nabu"])
    catalog.upsert_from_entities(db, "biscuit", biscuit)
    return db


def add_device(db, did, model="cannoli", group_id=None, **kw):
    db.upsert_device(did, host=f"10.0.0.{abs(hash(did)) % 250}", model=model, group_id=group_id,
                     pending=0, **kw)


def add_group(db, name, parent=None) -> int:
    return db.add_group(name, parent)
