# CLAUDE.md

Guidance for Claude Code (and anyone else) working in this repository.

## What this is

A fleet controller for [TECHO5](https://github.com/HuskerMinion/techo5) Echo devices. Each device speaks the
ESPHome native API (port 6053, Noise PSK). This app is a **second API client** beside Home Assistant: it
sets a value for the whole fleet, a model, a group or one device, keeps devices on it, and reports drift.
The design, the REST contract and the scope model are in [PLAN.md](PLAN.md); read it before changing the
API or the database.

## Layout

```
techo5ctl/            Python 3.15, aiohttp, aioesphomeapi, zeroconf, psycopg 3 (PostgreSQL)
  app.py              entry point: config from env, DB, DeviceManager, web app
  db.py               Postgres schema + migrations (append-only list, schema_version) and all SQL
  sqlite_import.py    one-time import of the pre-Postgres SQLite file
  scopes.py           PURE value resolution: fleet -> model -> groups (root to leaf) -> device
  catalog.py          entity info -> catalog rows, value validation
  sections.py         key prefix -> section name, PROTECTED keys (device-only)
  devices.py          DeviceManager, one aioesphomeapi link per device
  reconcile.py        desired vs reported values -> writes, drift
  discovery.py        zeroconf browser for _esphomelib._tcp
  secrets.py          Fernet encryption of PSKs at rest
  auth.py             users (bcrypt), first-start setup, hashed session tokens, login throttle,
                      cross-site write check
  api.py              REST routes + /api/events websocket
  ha_import.py        reads PSKs from Home Assistant's .storage
  static/             dashboard, no build step (see below)
tests/                pytest; tests/e2e/run.sh runs the app against simulated devices
tools/fakedevice/     Go simulator of TECHO5 devices (real entity lists in fixtures/)
techo5_controller/    Home Assistant app (repository.yaml at the top), builds a pinned commit from GitHub;
                      see docs/home-assistant-app.md. Docker Compose stays the main way to run it.
```

## Commands

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
docker run -d --name techo5-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:17-alpine
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55432 POSTGRES_DB=postgres POSTGRES_USER=postgres POSTGRES_PASSWORD=test
.venv/bin/python -m pytest -q                         # unit + API tests (a schema per test, needs the Postgres)
tests/e2e/run.sh                                      # end to end, needs go (own database, or docker)
DATA_DIR=./data .venv/bin/python -m techo5ctl         # run locally on :8790 (setup page on first start)
cd tools/fakedevice && go run . --count 3 --psk <base64 32 bytes>  # simulated devices
docker build -t techo5-controller .                   # image (linux/amd64 for x86 hosts: --platform)
```

Dashboard without a backend: serve `techo5ctl/static` with any static server and open
`/?mock=1&auth=1`. `static/dev/mock.js` answers every API call in memory.

## Dashboard rules

- Plain ES modules: Preact + htm vendored in `static/vendor` (pinned, `SHA256SUMS`), an import map in
  `index.html`, no bundler, no npm. Keep it that way.
- The look follows the TECHO5 device's own setup page (`echod/internal/feature/setup/tabs.go`, `head()`):
  the first block of `app.css` is that page's CSS verbatim with the Round palette. Change controller-only
  styles in the second block, not the copied one, so it can be re-synced.
- Same structure as the device page: a rail of tabs with a line under each (Devices first, Models last),
  sections as `<details class="card">` accordions, labels above full-width fields, switches as checkboxes.
- Every API call goes through `api()` in `static/api.js` with relative URLs (the app may sit behind a
  reverse proxy on a sub-path).

## Backend rules

- `scopes.py` and `catalog.py` stay pure (no I/O); they are tested hard. Add a test with every change there.
- Migrations are append-only in `db.py`; never edit a shipped one.
- Protected keys (`sections.PROTECTED`: mic mute, SSH, setup page, remote API, update install, ...) are
  device-only and never inherited. Do not loosen that. The one exception, the owner's choice
  (2026-12-16): `update_automatically` can be set fleet-wide, since updates come from this controller.
- A key no scope sets is unmanaged and must never be written to a device.
- Callers write `?` placeholders through `db.q`/`db.x`; group statements that belong together in `db.tx()`.
- Every API write is refused cross-site (`auth.cross_site`); keep new write routes under `/api/` and read
  JSON bodies with `body_of()` (it insists on `Content-Type: application/json`).
- PSKs are only stored encrypted (`secrets.py`) and never logged; revealing one is audited.

## Conventions

- Don't commit or push unless asked. Never commit `.env`, `data/` or real PSKs, MACs or IPs; the mock
  and fixtures use documentation values (`AA:BB:CC:…`, `192.168.1.x`, made-up keys).
- Keep the image small: runtime deps only in `requirements.txt`, dev deps in `requirements-dev.txt`.
