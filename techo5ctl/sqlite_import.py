"""One-time move of a pre-Postgres SQLite database (DATA_DIR/techo5ctl.db) into Postgres.

Runs at start when the SQLite file exists and the Postgres database is still empty. Everything is
copied in one transaction; on success the file is renamed to techo5ctl.db.migrated so it never runs
twice and stays around as a backup. secret.key stays in DATA_DIR: the PSKs are copied still encrypted.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from .db import Database

log = logging.getLogger("techo5ctl.import")

# Parents before children (foreign keys); system last so the Postgres schema_version wins.
# Sessions are not copied (tokens are now stored hashed): everyone signs in once more.
ORDER = ("groups", "devices", "catalog", "scope_values", "audit", "users", "system")


def maybe_import(db: Database, path: Path) -> bool:
    if not path.exists():
        return False
    if not db.is_empty():
        log.warning("%s exists but the Postgres database already has data: not importing it", path)
        return False
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    counts: dict[str, int] = {}
    try:
        have = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        with db.tx():
            for table in ORDER:
                if table not in have:
                    continue
                rows = src.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608 (fixed names)
                if table == "system":
                    rows = [r for r in rows if r["key"] != "schema_version"]
                if table == "groups":           # parents first, whatever the id order
                    rows = _parents_first(rows)
                if not rows:
                    counts[table] = 0
                    continue
                cols = rows[0].keys()
                conflict = " ON CONFLICT DO NOTHING" if table == "system" else ""
                with db.conn.cursor() as cur:
                    cur.executemany(f"INSERT INTO {table} ({','.join(cols)}) "
                                    f"VALUES ({','.join(['%s'] * len(cols))}){conflict}",
                                    [tuple(r) for r in rows])
                counts[table] = len(rows)
            for table in ("groups", "audit"):    # identity columns continue after the copied ids
                db.x(f"SELECT setval(pg_get_serial_sequence('{table}','id'), "
                     f"COALESCE((SELECT MAX(id) FROM {table}), 0) + 1, false)")
    finally:
        src.close()
    path.rename(path.with_name(path.name + ".migrated"))
    for extra in ("-wal", "-shm"):
        p = path.with_name(path.name + extra)
        if p.exists():
            p.rename(path.with_name(path.name + ".migrated" + extra))
    log.info("imported %s into Postgres: %s", path.name, ", ".join(f"{t} {n}" for t, n in counts.items()))
    return True


def _parents_first(rows):
    by_id, out, done = {r["id"]: r for r in rows}, [], set()

    def visit(r, seen=()):
        if r["id"] in done or r["id"] in seen:
            return
        p = by_id.get(r["parent_id"])
        if p is not None:
            visit(p, (*seen, r["id"]))
        done.add(r["id"])
        out.append(r)
    for r in rows:
        visit(r)
    return out
