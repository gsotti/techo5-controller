# Contributing

Bug reports, testing with your own devices and pull requests are welcome.

## Reporting a problem

Open an issue with the controller version, the device models and TECHO5 versions involved, what you did,
what you expected and what happened, and the container log around it (`docker logs techo5-controller`).
Remove anything personal first: PSKs, MAC addresses, IP addresses, names.

## Working on it

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
docker run -d --name techo5-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:17-alpine
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=55432 POSTGRES_DB=postgres POSTGRES_USER=postgres POSTGRES_PASSWORD=test
.venv/bin/python -m pytest -q           # each test gets its own schema, dropped afterwards
tests/e2e/run.sh            # against three simulated devices (needs Go)
```

No hardware needed: `tools/fakedevice` simulates a biscuit, cannoli and cronos with their real entity
lists, and the dashboard runs on its own with `?mock=1&auth=1` (see [CLAUDE.md](CLAUDE.md)).

- The design and REST contract are in [PLAN.md](PLAN.md). Change them there first if a PR changes them.
- `scopes.py` and `catalog.py` are pure and need a test with every change.
- Database migrations are append-only.
- The dashboard has no build step; keep it plain ES modules with the vendored Preact + htm.

## Pull requests

Keep them focused, describe what changed and how you tested it, and make sure `pytest` passes. By
contributing you agree your work is released under the MIT License.
