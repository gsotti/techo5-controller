# Home Assistant app

Docker Compose (see the README) is the main way to run the controller. This repository is also a Home
Assistant app repository (apps were called add-ons before), for Home Assistant OS or another Supervisor
installation. The packaging was contributed in issue #12.

Users add `https://github.com/gsotti/techo5-controller` under **Settings → Apps → App store → ⋮ →
Repositories**. Home Assistant builds the image on their machine, so no registry is needed.

```
repository.yaml          makes the repository installable from the app store
techo5_controller/       the app: config.yaml, Dockerfile, rootfs/, DOCS.md (shown in Home Assistant)
```

## How it works

- The image is Home Assistant's Debian base with PostgreSQL 17, Python and the controller, fetched from
  GitHub at the commit `TECHO5CTL_COMMIT` in `techo5_controller/Dockerfile`.
- s6-overlay runs two services, `postgres` and `controller`. If either exits with an error, the app stops.
- PostgreSQL listens on a Unix socket only, with peer authentication, so the controller runs without a
  password (`POSTGRES_HOST=/run/postgresql`).
- `/data/postgres` holds the database. `/data/techo5` is the controller's `DATA_DIR` (`secret.key`, wake
  words, firmware).
- Ingress (the sidebar page) and direct access both use port 8790. The sidebar frames the dashboard from
  Home Assistant's origin, so the app sets `FRAME_ANCESTORS='self'`; the Docker default stays `'none'`.
- Host networking is used for mDNS and for devices fetching wake words and firmware.
- Home Assistant's configuration is mounted read-only, for the ESPHome key import (`HA_STORAGE`).
- Backups are cold: the app stops briefly so the database files are consistent.

## Releasing a new version

1. Push the controller change to GitHub `main`.
2. Set `TECHO5CTL_COMMIT` in `techo5_controller/Dockerfile` to that commit.
3. If `requirements.txt` changed, update `techo5_controller/constraints.txt`, which pins the Python
   packages (`tests/test_config.py` fails when a requirement is missing or pinned too low).
4. Raise `version` in `techo5_controller/config.yaml` and add a line to its `CHANGELOG.md`.

Home Assistant offers an update only when `version` changes.

Moving to a newer PostgreSQL major version needs a data migration. The app refuses to start, and changes
nothing, if the versions do not match.

## Tested

- By the contributor: `config.yaml` and `repository.yaml` against Supervisor's validation; the start-up
  scripts (first start, restart, clean shutdown, restored files with another owner, a database version
  mismatch); the setup page, sign-in, live updates and key import through a simulated ingress proxy.
- Not yet: aarch64, and a real Home Assistant OS install.
