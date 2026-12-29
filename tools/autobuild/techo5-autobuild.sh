#!/bin/bash
# Keeps the controller's own TECHO5 build on top of the official releases, on nero.
#
# Hourly (cron): when HuskerMinion/techo5-dot has published a new release, or the sglabs branch of the
# fork has new commits, it
#   1. merges upstream techo5 main into the fork's sglabs branch (locally; nothing is pushed),
#   2. runs the daemon's tests for the Dot boards,
#   3. builds echod for each board below, stamped with the controller's public key and address,
#   4. takes the release's root filesystem for that board (checked against the release key's signature),
#      puts our echod in it, and offers both through the controller (python -m techo5ctl.firmware add).
# A merge conflict or a failed test stops it: nothing is uploaded, the dots stay where they are, and the
# result goes to the controller's Firmware page (firmware/autobuild.json) and to Unraid's notifications.
#
#   techo5-autobuild.sh          check, build when something changed
#   techo5-autobuild.sh --force  build even when nothing changed
set -uo pipefail

W=${W:-/mnt/user/appdata/techo5-build}
DATA=${DATA:-/mnt/user/appdata/techo5-controller}   # the controller's DATA_DIR on the host
CONTROLLER=${CONTROLLER:-techo5-controller}
CUSTOM_URL=${CUSTOM_URL:-http://192.168.1.111:8790}
UPSTREAM=https://github.com/HuskerMinion/techo5.git
FORK=https://github.com/gsotti/techo5.git
BRANCH=sglabs
RELEASES=https://github.com/HuskerMinion/techo5-dot/releases
RELEASE_KEY=KVUuQUbhyKwPBbIneqFEvXYSI+3Hkfu/heCTy5YNVMk=
GO_IMAGE=golang:1.27-bookworm
# arch, go build tags, the release's rootfs file name prefix
BOARDS=("arm-dot dot techo5-dot-rootfs" "arm-brownie dot,cannoli,brownie techo5-brownie-rootfs" "arm-cannoli dot,cannoli techo5-cannoli-rootfs")
STATE=$W/autobuild.state
LOG=$W/autobuild.log
STATUS=$DATA/firmware/autobuild.json

exec 9>"$W/autobuild.lock"
flock -n 9 || exit 0
mkdir -p "$W/out" "$W/gomod" "$W/gocache" "$W/base"
exec >>"$LOG" 2>&1
echo "=== $(date -u +%FT%TZ) start"

status() { # result message [version]
	local now; now=$(date -u +%FT%TZ)
	mkdir -p "$(dirname "$STATUS")"
	printf '{"at":"%s","result":"%s","message":%s,"version":"%s","release":"%s","upstream":"%s","fork":"%s"}\n' \
		"$now" "$1" "$(printf '%s' "$2" | python_json)" "${3:-}" "${TAG:-}" "${UP_SHA:-}" "${FORK_SHA:-}" >"$STATUS.tmp"
	chown 10001 "$STATUS.tmp" 2>/dev/null; mv "$STATUS.tmp" "$STATUS"
	echo "result: $1: $2"
}
python_json() { printf '"%s"' "$(tr '\n\t' '  ' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')"; }
notify() { /usr/local/emhttp/webGui/scripts/notify -e "TECHO5 autobuild" -s "$1" -d "$2" -i "$3" >/dev/null 2>&1 || true; }
fail() { status failed "$1"; notify "TECHO5 build failed" "$1" warning; echo "=== failed"; exit 1; }
gorun() { # a command in the Go image, as uid 1000, on the work tree
	docker run --rm --user 1000:1000 -e HOME=/tmp -e GOCACHE=/gocache -e GOMODCACHE=/gomod -e CGO_ENABLED=0 \
		-e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0='*' \
		-v "$W:/w" -v "$W/gomod:/gomod" -v "$W/gocache:/gocache" -w /w "$@"
}
pyrun() { docker run -i --rm --user 1000:1000 -v "$W:/w" -w /w --entrypoint python "$CTL_IMAGE" "$@"; }

CTL_IMAGE=$(docker inspect -f '{{.Config.Image}}' "$CONTROLLER" 2>/dev/null) || fail "the controller container $CONTROLLER is not there"
CUSTOM_KEY=$(docker exec "$CONTROLLER" python -m techo5ctl.firmware key) || fail "could not read the controller's public key"

# --- what is there to build ----------------------------------------------------------------------------
TAG=$(curl -fsSI "$RELEASES/latest" | sed -n 's#^location: .*/tag/\([^[:space:]]*\).*#\1#ip' | tail -1)
[ -n "$TAG" ] || fail "could not read the latest release of HuskerMinion/techo5-dot"
REL=${TAG#dot-}                      # v1.0.105
chown -R 1000:1000 "$W/out" "$W/base" "$W/gomod" "$W/gocache" 2>/dev/null
if [ ! -d "$W/repo/.git" ]; then
	rm -rf "$W/repo"; mkdir -p "$W/repo"; chown 1000:1000 "$W/repo"
	gorun "$GO_IMAGE" git clone -q --origin upstream "$UPSTREAM" /w/repo || fail "cloning techo5 failed"
	gorun -w /w/repo "$GO_IMAGE" git remote add fork "$FORK"
fi
gorun -w /w/repo "$GO_IMAGE" git fetch -q upstream main || fail "fetching upstream techo5 failed"
gorun -w /w/repo "$GO_IMAGE" git fetch -q fork "$BRANCH" || fail "fetching the fork's $BRANCH branch failed"
UP_SHA=$(git -c safe.directory='*' -C "$W/repo" rev-parse --short upstream/main)
FORK_SHA=$(git -c safe.directory='*' -C "$W/repo" rev-parse --short "fork/$BRANCH")

LAST=$(cat "$STATE" 2>/dev/null)     # "<tag> <fork sha> <n> <suffix>"
read -r LAST_TAG LAST_FORK LAST_N LAST_SUFFIX <<<"$LAST"
if [ "${1:-}" != "--force" ] && [ "$TAG" = "${LAST_TAG:-}" ] && [ "$FORK_SHA" = "${LAST_FORK:-}" ]; then
	echo "nothing new ($TAG, fork $FORK_SHA)"; exit 0
fi
# The version ranks above the release it is built on: its next patch, with our prerelease. A rebuild on
# the same release (the fork changed) counts up the prerelease.
#
# The prerelease was "sglabs" before it was "custom". Home Assistant ranks prereleases by their text, and
# "custom" sorts before "sglabs": a rebuild on a release already built as -sglabs.N keeps that name (a
# state line from then has no suffix), or v1.0.113-custom.2 would rank below v1.0.113-sglabs.1 and never
# be offered. The next release's patch number ranks above either, so it starts as -custom.1.
IFS=. read -r MA MI PA <<<"${REL#v}"
N=1 SUFFIX=custom
if [ "$TAG" = "${LAST_TAG:-}" ]; then
	N=$(( ${LAST_N:-0} + 1 )) SUFFIX=${LAST_SUFFIX:-sglabs}
fi
VERSION="v$MA.$MI.$((PA + 1))-$SUFFIX.$N"
echo "building $VERSION: release $TAG, upstream $UP_SHA, fork $FORK_SHA"

# --- merge ----------------------------------------------------------------------------------------------
gorun -w /w/repo "$GO_IMAGE" sh -c "git merge --abort 2>/dev/null; git reset -q --hard && git checkout -q -B build fork/$BRANCH" \
	|| fail "checking out fork/$BRANCH failed"
if ! out=$(gorun -w /w/repo -e GIT_AUTHOR_NAME=autobuild -e GIT_AUTHOR_EMAIL=autobuild@localhost \
	-e GIT_COMMITTER_NAME=autobuild -e GIT_COMMITTER_EMAIL=autobuild@localhost \
	"$GO_IMAGE" git merge --no-edit -q upstream/main 2>&1); then
	files=$(git -c safe.directory='*' -C "$W/repo" diff --name-only --diff-filter=U | head -10 | tr '\n' ' ')
	gorun -w /w/repo "$GO_IMAGE" git merge --abort
	fail "merging upstream $UP_SHA into $BRANCH ($FORK_SHA) conflicts: $files. Merge it on the Mac, push $BRANCH, and the next run builds it."
fi
MERGED=$(git -c safe.directory='*' -C "$W/repo" rev-parse --short HEAD)

# --- test -----------------------------------------------------------------------------------------------
# TestThePhonesProcessIsRoots (echod lib/seccheck) wants process 1 to be root's and skips only when the
# test runs as root. Here it runs as uid 1000 in a container whose process 1 is the test itself, so it
# can never pass; it says nothing about the build.
SKIP='^TestThePhonesProcessIsRoots$'
for b in "${BOARDS[@]}"; do
	read -r arch tags prefix <<<"$b"
	echo "-- tests [$tags]"
	if ! out=$(gorun -w /w/repo/echod "$GO_IMAGE" go test -skip "$SKIP" -tags "$tags" ./... 2>&1); then
		echo "$out" | grep -E "^(--- FAIL|FAIL|panic)" | head -20
		# A few tests time out now and then when every package runs at once; the failed packages get
		# one more run on their own, and only a second failure stops the build.
		pkgs=$(echo "$out" | sed -n 's/^FAIL[[:space:]]\{1,\}\(github.com[^[:space:]]*\).*/\1/p' | sort -u | tr '\n' ' ')
		echo "-- retrying alone: ${pkgs:-(no package named)}"
		if [ -z "$pkgs" ] || ! out=$(gorun -w /w/repo/echod "$GO_IMAGE" go test -count=1 -skip "$SKIP" -tags "$tags" $pkgs 2>&1); then
			echo "$out" | grep -E "^(--- FAIL|FAIL|panic)" | head -20
			fail "tests fail for $arch after merging upstream $UP_SHA: $(echo "$out" | grep -E '^--- FAIL' | head -5 | tr '\n' ' ')"
		fi
		echo "   passed on the retry"
	fi
done

# --- build, repack, offer -------------------------------------------------------------------------------
curl -fsSL -o "$W/base/manifest.json" "$RELEASES/download/$TAG/manifest.json" \
	&& curl -fsSL -o "$W/base/manifest.json.sig" "$RELEASES/download/$TAG/manifest.json.sig" \
	|| fail "could not fetch $TAG's manifest"
chown 1000:1000 "$W/base"/*
L=github.com/HuskerMinion/techo5/echod/internal/layout
U=github.com/HuskerMinion/techo5/echod/internal/update
BUILT=""
for b in "${BOARDS[@]}"; do
	read -r arch tags prefix <<<"$b"
	echo "-- build $arch"
	ldflags="-s -w -X '$L.Version=$VERSION' -X '$L.GitCommit=$MERGED+sglabs' -X '$L.BuildDate=$(date -u +%FT%TZ)' -X '$U.customKey=$CUSTOM_KEY' -X '$U.customURL=$CUSTOM_URL'"
	gorun -w /w/repo/echod -e GOOS=linux -e GOARCH=arm -e GOARM=7 "$GO_IMAGE" \
		go build -tags "$tags" -trimpath -ldflags "$ldflags" -o "/w/out/echod-$arch" ./cmd/echod || fail "building $arch failed"
	# -X on a name the code no longer has is silently ignored, and such a build would never ask this
	# controller again: refuse it unless the key really is in the binary.
	grep -qaF "$CUSTOM_KEY" "$W/out/echod-$arch" || fail "the $arch build does not carry the controller's key (update.customKey); is the fork's custom update server code there?"
	rootfs="$prefix-$REL.tar.gz"
	curl -fsSL -o "$W/base/$rootfs" "$RELEASES/download/$TAG/$rootfs" || fail "could not fetch $rootfs from $TAG"
	chown 1000:1000 "$W/base/$rootfs"
	pyrun - "$arch" "$rootfs" "$RELEASE_KEY" <<'EOF' || fail "$TAG's $arch root filesystem does not match its signed manifest"
import base64, hashlib, json, sys
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
arch, rootfs, key = sys.argv[1:4]
m = open('base/manifest.json', 'rb').read()
Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(
    base64.b64decode(open('base/manifest.json.sig').read().strip()), m)
want = json.loads(m)['rootfs'][arch]['sha256']
h = hashlib.sha256()
with open('base/' + rootfs, 'rb') as f:
    for chunk in iter(lambda: f.read(1 << 20), b''):
        h.update(chunk)
assert h.hexdigest() == want, 'sha256 differs'
print('release signature and sha256 ok')
EOF
	board=${prefix%-rootfs}
	out="$board-rootfs-$VERSION.tar.gz"
	pyrun /w/repack-rootfs.py --base "base/$rootfs" --echod "out/echod-$arch" \
		--release "$board $VERSION ($MERGED+sglabs)" --out "out/$out" || fail "repacking $arch failed"
	# The boards with the delta client (echod deltaBoard) get the per-file pack and index too: their store
	# is shared with Fire OS and has no room for the tarball beside a second tree, so without them every
	# update is in place and only fits while the release stays small. Checked with -verify before upload.
	extra=() delta=()
	case "$arch" in arm-cannoli | arm-brownie)
		pack="$board-files-$VERSION.pack" idx="$board-files-$VERSION.idx.gz"
		gorun -w /w/repo/echod "$GO_IMAGE" go run ./cmd/mkpack -board "$arch" -version "$VERSION" \
			-rootfs "/w/out/$out" -out-dir /w/out || fail "making the $arch delta pack failed"
		gorun -w /w/repo/echod "$GO_IMAGE" go run ./cmd/mkpack -verify -board "$arch" -version "$VERSION" \
			-rootfs "/w/out/$out" -index "/w/out/$idx" -pack "/w/out/$pack" || fail "the $arch delta pack does not rebuild its rootfs"
		extra=("$W/out/$pack" "$W/out/$idx")
		delta=(--pack "/app/data/tmp-autobuild/$pack" --index "/app/data/tmp-autobuild/$idx")
		;;
	esac
	mkdir -p "$DATA/tmp-autobuild" && cp "$W/out/echod-$arch" "$W/out/$out" "${extra[@]}" "$DATA/tmp-autobuild/" && chown -R 10001 "$DATA/tmp-autobuild"
	notes="TECHO5 $REL (upstream $UP_SHA) with the sglabs changes ($FORK_SHA), built $(date -u +%F)."
	docker exec "$CONTROLLER" python -m techo5ctl.firmware add --arch "$arch" --version "$VERSION" \
		--binary "/app/data/tmp-autobuild/echod-$arch" --rootfs "/app/data/tmp-autobuild/$out" "${delta[@]}" --notes "$notes" \
		|| { rm -rf "$DATA/tmp-autobuild"; fail "uploading $arch to the controller failed"; }
	rm -rf "$DATA/tmp-autobuild" "$W/base/$rootfs" "$W/out/$out" "${extra[@]}"
	BUILT="$BUILT $arch"
done
docker exec "$CONTROLLER" sh -c 'rm -rf /app/data/firmware/.incoming'

echo "$TAG $FORK_SHA $N $SUFFIX" >"$STATE"
status ok "$VERSION offered for$BUILT (release $TAG, upstream $UP_SHA, fork $FORK_SHA)" "$VERSION"
notify "TECHO5 $VERSION offered" "Built on $TAG with the sglabs changes; offered for$BUILT." normal
echo "=== done"
