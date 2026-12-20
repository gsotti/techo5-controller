# TECHO5 Controller — plan

A fleet controller for TECHO5 devices (Echo Show/Spot/Dot running HuskerMinion/techo5 and
techo5-dot), modelled on [EchoMuse](https://github.com/wilbowes/EchoMuse)'s controller. TECHO5 has no controller: each Echo is an ESPHome-API
device that Home Assistant talks to directly. This controller is a **second ESPHome API client**
alongside Home Assistant. go-esphome-device v0.0.21 serves several connections at once and broadcasts
state to all of them (server.go `conns`, `Broadcast`).

## Why the ESPHome API, not the other interfaces

| Interface | Coverage | Headless? | Verdict |
|---|---|---|---|
| ESPHome native API :6053 (Noise PSK) | ~309 entities, all writable, ~49 actions | yes, with the PSK HA already has | **primary** |
| Signed Remote API :8181/api/v1 | entities, but privacy/security/mic/update/network are read-only | needs a human "Make a key" per device | later, logs only |
| Setup page `/setup/settings.json` + `/setup/restore` | whole state.json | let-in via the ESPHome button `setup_let_in` | phase 3: backup/restore |
| SSH | raw state.json, needs a daemon restart | keys via `ssh_keys` action | no |

## Settings model

- **Setting = an ESPHome entity** of kind `switch`, `number`, `select`, `text` (plus `light` for
  the ring, phase 2). The key is the entity's `object_id` (e.g. `speaker_volume`, `wake_word`).
  Buttons, sensors, binary sensors and `update` are not settings; buttons are **actions**.
- **The catalog is discovered**, not hand-written: on connect the controller lists entities and stores
  each key's metadata (kind, name, icon, entity_category, min/max/step/unit, options, mode, max
  length) in `catalog`, per model. A key exists for a device iff that device lists the entity: that IS
  capability gating. The UI disables a control on a device that lacks the key, with the reason.
- **Sections** are derived from the key prefix (`speaker_*` → Speaker, `wake_*` → Wake word, …) by a
  small static map in `techo5ctl/sections.py`, falling back to "Other".
- **Protected keys** (never inherited, device-only, and shown with a lock): microphone mute, `ssh`,
  `setup_page`, `remote_api`, update install/auto, settings lock, anything `entity_category=config`
  in the security/privacy sections. List in `techo5ctl/sections.py: PROTECTED`.

## Scopes ("fleet, per device, and everything in between")

Resolution order, most specific wins, per **key**:

```
fleet  →  model (biscuit, cannoli, cronos, …; automatic)  →  group chain (root → leaf)  →  device
```

- **Groups** are user-made and nest (`parent_id`): e.g. *Upstairs → Kids' rooms → Emma*. A device
  is in at most one leaf group; its chain is that group's ancestors.
- Every scope stores only the keys it sets (`scope_values(scope_type, scope_id, key, value_json)`).
  An unset key inherits. "Reset to inherit" deletes the row.
- A key no scope sets is **unmanaged**: the controller never writes it, and shows the device's own
  value.
- The UI shows, per key on every scope page: the effective value, **where it comes from** (badge:
  Fleet / Model: cannoli / Group: Upstairs / Device), and which devices below override it (as
  EchoMuse's `fleetOverrides`).
- Values are validated against the catalog (range, step, options, length) before they are stored;
  a value a particular device cannot take (option missing on that model) is skipped for it and
  reported, never sent.

## Reconcile and drift

- On connect, and whenever a scope value changes, the controller computes the desired value for
  every managed key and writes only keys whose reported state differs.
- A state change from elsewhere (HA, the device's screen) on a managed key is **drift**. Per fleet
  policy `drift_policy`: `report` (default: flag it in the UI with *Re-apply* / *Keep as device
  override*) or `enforce` (re-apply after 5 s debounce).
- Everything written is logged in `audit` (who, scope, key, old, new, devices reached).

## Devices

- **Discovery**: zeroconf browse `_esphomelib._tcp`, keep services whose TXT has
  `platform=echolocal` or project name containing `techo5`; also `_techo5._tcp`. Manual add by
  host too.
- **Adoption**: a discovered device is `pending` until an admin supplies its Noise PSK (paste it,
  or import from Home Assistant's `.storage/core.config_entries` if that file is mounted at
  `HA_STORAGE`). The PSK is stored encrypted at rest (Fernet, key in `data/secret.key`).
- **Identity**: MAC (from device_info), name, model/board, TECHO5 version (device_info
  `project_version`), IP, online/last_seen.
- **Actions**: per device and per group/fleet (fan-out): press any button entity (restart, check
  for updates, …), firmware update via the `update` entity, update channel.

## Architecture

```
techo5ctl/              Python 3.12, aiohttp, aioesphomeapi, zeroconf, psycopg 3 (PostgreSQL)
  app.py                entry: config from env, DB, DeviceManager, web app, run
  db.py                 schema + migrations (append-only list, schema_version), all SQL
  scopes.py             PURE resolution: resolve(device, scope rows, catalog) -> {key: (value, source)}
  catalog.py            entity info -> catalog rows; validation (validate(meta, value))
  sections.py           prefix -> section map, PROTECTED
  devices.py            DeviceManager: one DeviceLink per device (aioesphomeapi), reconnect, state cache
  reconcile.py          desired vs reported -> writes; drift detection
  discovery.py          zeroconf browser
  secrets.py            Fernet at rest
  auth.py               users (bcrypt), hashed session cookies, first-start setup page (or ADMIN_PASSWORD)
  api.py                REST routes + /api/events websocket
  static/               dashboard: index.html + app.js (Preact + htm, vendored, no build step)
tools/fakedevice/       Go simulator built on go-esphome-device that serves a TECHO5-like entity set
tests/                  pytest; scopes/catalog are pure and tested hard
Dockerfile, docker-compose.yml, .env.example
```

## REST contract (api.py)  — all JSON, all under auth except /api/auth/login|logout and /api/setup

```
POST /api/auth/login {username?, password} GET /api/auth/me      POST /api/auth/logout
POST /api/auth/password {current, new}     (own password; your other sessions end)
GET  /api/setup -> {needed}                POST /api/setup {username, password}  (only while no user exists)
GET  /api/users                            POST /api/users {username, password}
PUT  /api/users/{name}/password {password} DELETE /api/users/{name}   (not yourself, not the last one)
GET  /api/devices                          -> [{id, mac, name, model, version, ip, online, group_id,
                                               pending, reconciled, drift_count, last_seen}]
POST /api/devices {host, port?, psk}       manual add
POST /api/devices/{id}/adopt {psk}         DELETE /api/devices/{id}
PATCH /api/devices/{id} {name?, group_id?}
GET  /api/devices/{id}/settings            -> [{key, meta, reported, effective, source, managed, drift}]
GET  /api/devices/{id}/actions             -> [{key, name}]   POST /api/devices/{id}/actions/{key}
GET  /api/groups                           -> [{id, name, parent_id, device_ids}]
POST /api/groups {name, parent_id?}        PATCH /api/groups/{id}    DELETE /api/groups/{id}
GET  /api/catalog?model=                   -> [{key, section, meta, models:[...]}]
GET  /api/scopes/{type}/{id}/settings      type in fleet|model|group|device ; fleet id = "fleet"
                                            -> [{key, meta, value|null, inherited_value, inherited_from,
                                                 overridden_below:[{device_id|group_id, value}]}]
PUT  /api/scopes/{type}/{id}/settings/{key} {value}       DELETE same = reset to inherit
POST /api/scopes/{type}/{id}/actions/{key}  fan-out press
GET  /api/policy  PUT /api/policy {drift_policy}
GET  /api/audit?limit=
GET  /api/import/ha                        PSKs found in HA_STORAGE, matched by name/mac
WS   /api/events                           {type: device|state|drift|audit, ...}
GET  /healthz
```

## Deployment

- Image `techo5-controller:<version>` (`--build-arg VERSION=`), one container per site, any Docker host
  on the devices' LAN.
- `network_mode: host` (mDNS), port `WEB_PORT=8790`, volume `./data:/app/data`, healthcheck on
  `/healthz`, json-file log rotation.

## Phases

1. **This build**: everything above except setup-page backup/restore and the ring light.
2. Settings backup/restore through the setup page (`settings.json`), ring light, Remote API log
   stream, multi-user + roles, OIDC.
3. Published images (GitHub Container Registry) built by CI.

## Work split

| Worker | Owns | Depends on |
|---|---|---|
| A backend core | db.py, scopes.py, catalog.py, sections.py, secrets.py, auth.py, api.py, app.py, tests | contract above |
| B device link | devices.py, reconcile.py, discovery.py, HA import, tests against fakedevice | A's db/scopes signatures (fixed below) |
| C dashboard | static/ | REST contract |
| D simulator + packaging | tools/fakedevice, Dockerfile, compose, e2e smoke | — |

Fixed Python signatures between A and B:

```python
# scopes.py (A)
def chain_for(db, device_id) -> list[tuple[str, str]]          # [("fleet","fleet"),("model","cannoli"),("group","3"),…,("device","<id>")]
def resolve(db, device_id) -> dict[str, tuple[object, str]]    # key -> (value, "fleet"|"model:x"|"group:3"|"device")
# catalog.py (A)
def upsert_from_entities(db, model: str, entities: list[dict]) -> None   # entity dicts as below
def validate(meta: dict, value) -> tuple[bool, str]
# entity dict B passes to A: {key, kind, name, icon, entity_category, min, max, step, unit, options, mode, max_length}
# devices.py (B)
class DeviceManager:
    async def start(self); async def stop(self)
    def snapshot(self) -> list[dict]                                # live state for /api/devices
    def reported(self, device_id) -> dict[str, object]             # key -> current state
    async def set_value(self, device_id, key, value) -> bool
    async def press(self, device_id, key) -> bool
    async def add(self, host, port, psk) -> str; async def adopt(self, device_id, psk)
    on_event: Callable[[dict], None]                                # api.py fans out to /api/events
# reconcile.py (B)
async def reconcile_device(mgr, db, device_id) -> dict  # {written:[...], skipped:[...], failed:[...]}
async def reconcile_all(mgr, db, device_ids=None)
```
