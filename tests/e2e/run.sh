#!/usr/bin/env bash
# End-to-end smoke test: 3 simulated TECHO5 devices + the controller from source, driven over REST.
# Usage: tests/e2e/run.sh        (from anywhere; needs go, curl, python3, and .venv with requirements)
# Database: a throwaway database on the Postgres in POSTGRES_HOST/_PORT/_USER/_PASSWORD (dropped
# afterwards), or, without POSTGRES_HOST, a throwaway postgres:17-alpine container (needs docker).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)"
WEB_PORT=18790
BASE="http://127.0.0.1:${WEB_PORT}"
JAR="$WORK/cookies"
SIM_PORT=16053                       # devices on 16053..16055, their /state on 17053..17055
PSK="$(python3 -c 'import os,base64;print(base64.b64encode(os.urandom(32)).decode())')"
PIDS=()
FAILS=0

PY="$ROOT/.venv/bin/python"; [ -x "$PY" ] || PY=python3
PG_CONTAINER=""
pgadmin() { # pgadmin SQL : run as the server's user against its maintenance database
  "$PY" -c "import os,psycopg,sys; c=psycopg.connect(host=os.environ['POSTGRES_HOST'],port=os.environ.get('POSTGRES_PORT','5432'),user=os.environ['POSTGRES_USER'],password=os.environ['POSTGRES_PASSWORD'],dbname=os.environ.get('POSTGRES_ADMIN_DB','postgres'),autocommit=True); c.execute(sys.argv[1])" "$1"
}

cleanup() {
  for p in "${PIDS[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null; done
  wait 2>/dev/null
  if [ -n "$PG_CONTAINER" ]; then docker rm -f "$PG_CONTAINER" >/dev/null 2>&1
  elif [ -n "${POSTGRES_DB:-}" ]; then pgadmin "DROP DATABASE IF EXISTS $POSTGRES_DB WITH (FORCE)" 2>/dev/null; fi
  [ "$FAILS" -ne 0 ] && echo "logs kept in $WORK" || rm -rf "$WORK"
}
trap cleanup EXIT

pass() { echo "  ok   $*"; }
fail() { echo "  FAIL $*"; FAILS=$((FAILS + 1)); }
api() { # api METHOD PATH [JSON]
  curl -sS -m 10 -b "$JAR" -c "$JAR" -X "$1" -H 'Content-Type: application/json' ${3:+-d "$3"} "$BASE$2"
}
jq_() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }
sim_value() { curl -sS -m 5 "http://127.0.0.1:$((SIM_PORT + 1000 + $1))/state" | jq_ "(lambda v: int(v) if isinstance(v, float) and v == int(v) else v)(d['values'].get('$2'))"; }
# expect IDX KEY WANT  : poll the sim's own state until the value arrives (reconcile is asynchronous)
expect() {
  local idx=$1 key=$2 want=$3 got="" i
  for i in $(seq 1 40); do
    got="$(sim_value "$idx" "$key" 2>/dev/null)"
    [ "$got" = "$want" ] && { pass "sim $idx $key = $want"; return 0; }
    sleep 0.5
  done
  fail "sim $idx $key = $got, want $want"
  return 1
}

echo "== build simulator"
(cd "$ROOT/tools/fakedevice" && CGO_ENABLED=0 go build -o "$WORK/fakedevice" .) || { echo "build failed"; exit 1; }

echo "== start 3 simulated devices (biscuit, cannoli, cronos)"
"$WORK/fakedevice" --count 3 --model biscuit --port "$SIM_PORT" --psk "$PSK" --no-mdns >"$WORK/sim.log" 2>&1 &
PIDS+=($!)

echo "== database"
if [ -z "${POSTGRES_HOST:-}" ]; then
  PG_CONTAINER="techo5-e2e-pg-$$"
  docker run -d --rm --name "$PG_CONTAINER" -e POSTGRES_PASSWORD=e2e -p 127.0.0.1::5432 postgres:17-alpine >/dev/null \
    || { echo "no POSTGRES_HOST and docker failed"; exit 1; }
  export POSTGRES_HOST=127.0.0.1 POSTGRES_USER=postgres POSTGRES_PASSWORD=e2e
  POSTGRES_PORT="$(docker port "$PG_CONTAINER" 5432/tcp | head -1 | sed 's/.*://')"; export POSTGRES_PORT
fi
for i in $(seq 1 60); do pgadmin "SELECT 1" 2>/dev/null && break; sleep 0.5; done
export POSTGRES_DB="techo5_e2e_$$"
pgadmin "CREATE DATABASE $POSTGRES_DB" && pass "database $POSTGRES_DB" || { fail "cannot create database"; exit 1; }

echo "== start controller on :$WEB_PORT (no ADMIN_PASSWORD: setup page)"
(cd "$ROOT" && DATA_DIR="$WORK/data" WEB_PORT=$WEB_PORT DISCOVERY=0 LOG_LEVEL=DEBUG DEVICE_URL="http://127.0.0.1:$WEB_PORT" \
  exec "$PY" -m techo5ctl) >"$WORK/controller.log" 2>&1 &
PIDS+=($!)
for i in $(seq 1 40); do curl -sf -m 2 "$BASE/healthz" >/dev/null && break; sleep 0.5; done
curl -sf -m 2 "$BASE/healthz" >/dev/null && pass "healthz" || { fail "controller did not start"; tail -20 "$WORK/controller.log"; exit 1; }

echo "== setup and login"
[ "$(curl -s "$BASE/api/setup" | jq_ "d['needed']")" = True ] && pass "setup needed on first start" || fail "setup not offered"
api POST /api/setup '{"username":"admin","password":"test-pass"}' | jq_ "d['username']" >/dev/null && pass "setup creates the first user" || { fail "setup"; exit 1; }
[ "$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{"password":"another1"}' "$BASE/api/setup")" = 409 ] && pass "setup refused once done" || fail "setup open twice"
api POST /api/auth/logout >/dev/null
[ "$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{"password":"nope"}' "$BASE/api/auth/login")" = 401 ] && pass "wrong password rejected" || fail "wrong password accepted"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/devices")" = 401 ] && pass "unauthenticated request rejected" || fail "api open without login"
api POST /api/auth/login '{"username":"admin","password":"test-pass"}' | jq_ "d['username']" >/dev/null && pass "login" || { fail "login"; exit 1; }

echo "== add devices manually"
# Three distinct host spellings of the same machine: the controller derives a manual device's id from the
# host alone ("host:<host>"), so three ports on one host would collapse into one device.
HOSTS=(127.0.0.1 localhost ::1)
IDS=()
for i in 0 1 2; do
  id="$(api POST /api/devices "{\"host\":\"${HOSTS[$i]}\",\"port\":$((SIM_PORT + i)),\"psk\":\"$PSK\"}" | jq_ "d['id']")"
  [ -n "$id" ] && IDS+=("$id") && pass "added sim $i as $id" || fail "add sim $i"
done
[ "${#IDS[@]}" -eq 3 ] || exit 1

echo "== wait for online"
# Online and reconciled: a device is reconciled a second after it connects (devices.py), and that pass
# writes the desired values over anything the simulator changed before it, which the drift test would
# read as the report policy rewriting the value.
for i in $(seq 1 60); do
  n="$(api GET /api/devices | jq_ "sum(1 for x in d if x['online'] and x['reconciled'])")"
  [ "$n" = 3 ] && break; sleep 0.5
done
[ "$n" = 3 ] && pass "3 devices online" || { fail "only ${n:-0} online"; tail -20 "$WORK/controller.log"; exit 1; }
api GET /api/devices | jq_ "', '.join(sorted('%s/%s/%s' % (x['name'], x['model'], x['version']) for x in d))" | sed 's/^/       /'
api GET /api/devices | jq_ "sorted(x['model'] for x in d)" | grep -q "biscuit.*cannoli.*cronos\|Dot 2.*Dot 5.*Show 5\|biscuit" && pass "models reported" || fail "models not reported"

# The controller re-keys a device from "host:<host>" to its MAC once device_info arrives: look the ids up
# again, in sim order (biscuit-sim-1, cannoli-sim-2, cronos-sim-3 are named by the simulator).
IDS=()
for m in biscuit cannoli cronos; do
  IDS+=("$(api GET /api/devices | jq_ "[x['id'] for x in d if x['model']=='$m' or '$m' in (x.get('name') or '')][0]")")
done
echo "       ids: ${IDS[*]}"

echo "== fleet speaker volume (key: volume)"
api PUT /api/scopes/fleet/fleet/settings/volume '{"value":10}' | jq_ "d['ok']" | grep -q True && pass "PUT fleet volume=10" || fail "PUT fleet volume"
for i in 0 1 2; do expect $i volume 10; done

echo "== group override"
GID="$(api POST /api/groups '{"name":"Upstairs"}' | jq_ "d['id']")"
api PATCH "/api/devices/${IDS[1]}" "{\"group_id\":$GID}" >/dev/null
api PATCH "/api/devices/${IDS[2]}" "{\"group_id\":$GID}" >/dev/null
api PUT "/api/scopes/group/$GID/settings/volume" '{"value":20}' >/dev/null
expect 0 volume 10; expect 1 volume 20; expect 2 volume 20

echo "== device override"
api PUT "/api/scopes/device/${IDS[2]}/settings/volume" '{"value":5}' >/dev/null
expect 0 volume 10; expect 1 volume 20; expect 2 volume 5
api GET "/api/devices/${IDS[2]}/settings" | jq_ "[(x['effective'], x['source']) for x in d if x['key']=='volume'][0]" | grep -q "5.*device" && pass "source reported as device" || fail "source not reported as device"

echo "== validation"
code="$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" -X PUT -H 'Content-Type: application/json' -d '{"value":99}' "$BASE/api/scopes/fleet/fleet/settings/volume")"
[ "$code" = 400 ] && pass "out-of-range value rejected (400)" || fail "volume=99 gave $code"

echo "== reset device override -> inherits group"
api DELETE "/api/scopes/device/${IDS[2]}/settings/volume" >/dev/null
expect 2 volume 20; expect 0 volume 10; expect 1 volume 20

echo "== drift (policy report, then enforce)"
curl -sS -X POST "http://127.0.0.1:$((SIM_PORT + 1000))/set?key=volume&value=27" >/dev/null
sleep 3
[ "$(sim_value 0 volume)" = 27 ] && pass "report policy leaves the changed value alone" || fail "report policy rewrote the value"
api GET "/api/devices/${IDS[0]}/settings" | jq_ "[x['drift'] for x in d if x['key']=='volume'][0]" | grep -q True && pass "drift flagged" || fail "drift not flagged"
api PUT /api/policy '{"drift_policy":"enforce"}' >/dev/null
curl -sS -X POST "http://127.0.0.1:$((SIM_PORT + 1000))/set?key=volume&value=28" >/dev/null
expect 0 volume 10

echo "== wake word over the API (wake_word_install: the devices fetch the files)"
"$PY" -c "
import io, json, sys, zipfile
b = io.BytesIO()
with zipfile.ZipFile(b, 'w') as z:
    z.writestr('hey_e2e.json', json.dumps(dict(type='micro', wake_word='Hey Etoe', micro={})))
    z.writestr('hey_e2e.tflite', b'T' * 3000)
open(sys.argv[1], 'wb').write(b.getvalue())" "$WORK/wake.zip"
res="$(curl -sS -m 60 -b "$JAR" -F "file=@$WORK/wake.zip;type=application/zip" "$BASE/api/scopes/fleet/fleet/wakewords")"
echo "$res" | jq_ "sorted((u['via'], u['answer']) for u in d['uploaded']) == [('api', 'Hey Etoe (hey_etoe)')] * 3 and not d['failed']" | grep -q True \
  && pass "3 devices installed it over the API" || { fail "wake word install: $res"; tail -20 "$WORK/controller.log"; }
[ "$(curl -sS "http://127.0.0.1:$((SIM_PORT + 1000))/log" | jq_ "[e['value'] for e in d if e['key'] == 'action:wake_word_install'][-1]['model']")" = 3000 ] \
  && pass "a device fetched the whole model" || fail "the device did not fetch the model"

echo "== sim log (writes the controller made)"
curl -sS "http://127.0.0.1:$((SIM_PORT + 1000 + 2))/log" | jq_ "[(e['kind'], e['key'], e['value']) for e in d]" | sed 's/^/       /'

echo
if [ "$FAILS" -eq 0 ]; then echo "PASS"; else echo "$FAILS FAILED"; exit 1; fi
