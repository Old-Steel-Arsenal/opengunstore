#!/usr/bin/env bash
# auto_deploy.sh from top to bottom against a fake compose wrapper and a fake docker — no docker, no ssh.
#   deploy/prod/tests/test_auto_deploy.sh
# The script runs unmodified in a scratch deploy/prod. The fakes keep the state it changes: the sites
# volume (apps.txt, the dumps), the release each container runs and the images on the host. What each
# function does is in test_roll_backend, test_extensions_loaded, test_prune_images, test_mcp_deploy.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "  ✔ $*"; }
bad() { fail=$((fail + 1)); echo "  ✘ $*"; }

mkdir -p "$T/bin"
# up.sh: $FAKE_FAILS is a glob; a call it matches fails. Paths in the container are $T/bench here.
cat > "$T/up.sh" <<'SH'
#!/usr/bin/env bash
F="$(cd "$(dirname "$0")/.." && pwd)"
echo "$*" >> "$F/log"
tag="$(sed -n 's/^CUSTOM_TAG=//p' "$F/prod/.env")"
sites="$F/bench/sites"
if [ -n "${FAKE_FAILS-}" ]; then case "$*" in $FAKE_FAILS) echo "fake: failed: $*" >&2; exit 1 ;; esac; fi
here() { local a=(); for a_ in "$@"; do a+=("${a_//\/home\/frappe\/frappe-bench/$F/bench}"); done; "${a[@]}"; }
case "$*" in
	"config --images") printf 'reg/pos:%s\nmariadb:11.8\n' "$tag" ;;
	"config --services") printf '%s\n' configurator db backend frontend websocket queue-short queue-long scheduler ;;
	"ps") echo "db Up (healthy)" ;;
	"ps -q backend") cut -d' ' -f1 "$F/backends" ;;
	"ps --services --status running") printf '%s\n' db backend frontend websocket queue-short queue-long scheduler ;;
	"up -d --no-deps configurator") printf '%s\n' frappe erpnext crm ffl_core ffl_integrations ffl_woo_sync > "$sites/apps.txt" ;;
	"run --rm --no-deps -T backend true")
		[ -z "${FAKE_HUP-}" ] || { kill -HUP $PPID; exit 0; }              # the SSH session drops
		echo ext_hello >> "$sites/apps.txt" ;;
	*"--scale backend=2 backend") echo x >> "$F/n"; echo "c$(wc -l < "$F/n" | tr -d ' ') reg/pos:$tag" >> "$F/backends" ;;
	"up -d --no-deps backend") echo "c00 reg/pos:$tag" > "$F/backends" ;;
	"exec -T backend test -f "*) ;;
	"exec -T backend "*|"run --rm --no-deps -T backend "*)
		if [ "$1" = exec ]; then [ -s "$F/backends" ] || exit 1; shift 3; else shift 5; fi
		case "$*" in
			"bench --site pos.example.com list-apps") printf '%s\n' frappe erpnext crm ffl_core ffl_woo_sync ;;
			"bench --site pos.example.com backup --backup-path-db "*)
				f="${6/#\/home\/frappe\/frappe-bench/$F/bench}"; mkdir -p "$(dirname "$f")"; echo "schema $(cat "$F/schema")" > "$f" ;;
			"bench --site pos.example.com migrate") echo "$tag" > "$F/schema"; "$F/bin/lock_state" ;;
			*sideload.pipeline_busy)                                              # $T/busy: one answer per call, "-" or none = idle
				a="$(head -n 1 "$F/busy")"; sed -i.bak 1d "$F/busy"; [ "${a:--}" = - ] || echo "\"$a\"" ;;
			*assert_switches*) echo '{"restored": [], "missing": []}' ;;
			bench*|/usr/local/bin/*) ;;
			*) here "$@" ;;
		esac ;;
esac
SH
# docker: the images on the host are $T/images ("<repo>:<tag> <id>"), a running container is a line of
# $T/backends; the MCP stack is off (MCP_ENABLED=0 in .env)
cat > "$T/bin/docker" <<'SH'
#!/usr/bin/env bash
F="$(cd "$(dirname "$0")/.." && pwd)"
echo "docker $*" >> "$F/log"
case "$1 $2" in
	"ps -aq") cut -d' ' -f1 "$F/backends" ;;
	"ps --format") cut -d' ' -f2 "$F/backends" ;;
	"inspect --format") shift 3; for c in "$@"; do ref="$(sed -n "s/^$c //p" "$F/backends")"; sed -n "s|^$ref ||p" "$F/images"; done ;;
	"inspect -f") echo true ;;
	"images --no-trunc") for repo; do :; done; grep "^$repo:" "$F/images" ;;
	rmi*) shift; for ref; do sed "s|^$ref .*||; /^\$/d" "$F/images" > "$F/images.new"; mv "$F/images.new" "$F/images"; done ;;
	rm*) for c; do :; done; sed "/^$c /d" "$F/backends" > "$F/backends.new"; mv "$F/backends.new" "$F/backends" ;;
esac
SH
printf '#!/bin/sh\nexec "$(dirname "$0")/lock_state"\n' > "$T/bin/sleep"  # the script's waits: none, but who holds the lock is noted
cat > "$T/bin/lock_state" <<'SH'
#!/usr/bin/env bash
F="$(cd "$(dirname "$0")/.." && pwd)"
[ -e "$F/agent.lock" ] || exit 0
exec 8<"$F/agent.lock"
if PATH="$F/bin:$PATH" flock -n 8; then echo "(agent lock free)" >> "$F/log"; else echo "(agent lock held)" >> "$F/log"; fi
SH
if ! command -v flock >/dev/null 2>&1; then                           # a Mac has none: flock <-n|-u|-w s> <fd>
	cat > "$T/bin/flock" <<'SH'
#!/usr/bin/env python3
import fcntl, sys, time
how, fd = sys.argv[1], int(sys.argv[-1])
if how == "-u":
	sys.exit(fcntl.flock(fd, fcntl.LOCK_UN))
end = time.time() + (float(sys.argv[2]) if how == "-w" else 0)
while True:
	try:
		sys.exit(fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB))
	except OSError:
		if time.time() >= end:
			sys.exit(1)
		time.sleep(0.1)
SH
fi
if ! sed --version >/dev/null 2>&1; then                              # BSD sed (a Mac): -i wants a suffix
	printf '#!/bin/sh\n[ "$1" = -i ] && { shift; exec /usr/bin/sed -i "" "$@"; }\nexec /usr/bin/sed "$@"\n' > "$T/bin/sed"
fi
chmod +x "$T/up.sh" "$T/bin"/*

store() {   # store: a host whose stack runs v1, with one extension
	rm -rf "$T/prod" "$T/bench"; mkdir -p "$T/prod/mcp" "$T/bench/sites"
	cp "$HERE/../auto_deploy.sh" "$T/up.sh" "$T/prod/"
	printf '%s\n' FRAPPE_SITE_NAME_HEADER=pos.example.com CUSTOM_TAG=v1 MCP_ENABLED=0 > "$T/prod/.env"
	printf '%s\n' frappe erpnext crm ffl_core ffl_integrations ffl_woo_sync ext_hello > "$T/bench/sites/apps.txt"
	echo '{"schema": 1, "extensions": {"ext_hello": {"version": "0.1.0"}}}' > "$T/bench/sites/extensions.json"
	echo "c0 reg/pos:v1" > "$T/backends"
	printf '%s\n' 'reg/pos:v1 sha256:1' 'mariadb:11.8 sha256:m' > "$T/images"
	echo v1 > "$T/schema"; : > "$T/busy"; : > "$T/agent.lock"
}
deploy() {   # deploy <tag>: the script's status in $rc, its output in $T/out, every call in $T/log
	: > "$T/log"; rc=0
	grep -q "^reg/pos:$1 " "$T/images" || echo "reg/pos:$1 sha256:${1#v}" >> "$T/images"
	env ${DEFAULT_LOCK:+-u LOCK} ${DEFAULT_LOCK:-LOCK="$T/agent.lock"} PATH="$T/bin:$PATH" bash "$T/prod/auto_deploy.sh" "$1" > "$T/out" 2>&1 </dev/null || rc=$?
}
line_of() { { grep -n -m1 -- "$1" "$T/log" || true; } | cut -d: -f1; }
dumps() { cat "$T"/bench/sites/.deploy-backups/pos.example.com/*-database.sql.gz 2>/dev/null | tr '\n' '|'; }

echo "== a release that goes through"
store; deploy v2
[ "$rc" = 0 ] && [ "$(cat "$T/schema")" = v2 ] && grep -q 'auto-deployed v2' "$T/out" && ok "exit 0, migrated" || bad "rc=$rc: $(cat "$T/out")"

echo "== the database is dumped by the old release before anything is replaced"
prep="$(line_of '^run --rm --no-deps -T backend true')"; dump="$(line_of '^exec -T backend bench .* backup --backup-path-db ')"; swap="$(line_of '^up -d --no-deps websocket')"
[ -n "$dump" ] && [ "$prep" -lt "$dump" ] && [ "$dump" -lt "$swap" ] && ok "after the extension layer is prepared, before the workers are recreated" || bad "prepared=$prep dump=$dump workers=$swap"
[ "$(dumps)" = "schema v1|" ] && ok "outside private/backups, where frappe deletes old dumps" || bad "dumps: '$(dumps)'"
file="$(cd "$T/bench/sites/.deploy-backups/pos.example.com" 2>/dev/null && ls ./*.sql.gz)" || file=none
grep -qF "sites/.deploy-backups/pos.example.com/${file#./}" "$T/out" && ok "the deploy says where it is" || bad "$file is not named: $(cat "$T/out")"

echo "== the dump fails: the deploy stops with the old release serving"
store; FAKE_FAILS='*backup --backup-path-db*' deploy v2
[ "$rc" != 0 ] && [ "$(cat "$T/backends")" = "c0 reg/pos:v1" ] && [ -z "$(line_of '^up -d --no-deps websocket')" ] && [ "$(cat "$T/schema")" = v1 ] \
	&& ok "non-zero, no container replaced, no migrate" || bad "rc=$rc log: $(cat "$T/log")"

echo "== a failed migrate keeps the dump from before it, also once the retry went through"
store; FAKE_FAILS='*bench*migrate' deploy v2
[ "$rc" != 0 ] && [ "$(dumps)" = "schema v1|" ] && ok "the failed deploy leaves its dump" || bad "rc=$rc dumps: $(dumps)"
echo "v2, half" > "$T/schema"; /bin/sleep 1; deploy v2
[ "$rc" = 0 ] && [ "$(dumps)" = "schema v1|schema v2, half|" ] && ok "the retry keeps both" || bad "rc=$rc dumps: $(dumps)"

echo "== a release that went through is undone by deploying the old tag: the dump from before it stays"
store; deploy v2; /bin/sleep 1; deploy v1
[ "$rc" = 0 ] && [ "$(dumps)" = "schema v1|schema v2|" ] && ok "v1, v2, back to v1: the dump of v1 is there to restore" || bad "rc=$rc dumps: $(dumps)"

echo "== the ten newest dumps are kept"
store; kept="$T/bench/sites/.deploy-backups/pos.example.com"; mkdir -p "$kept"
for n in 01 02 03 04 05 06 07 08 09 10 11; do echo "old $n" > "$kept/202601${n}_120000-database.sql.gz"; done
FAKE_FAILS='*bench*migrate' deploy v2
[ "$rc" != 0 ] && [ "$(dumps | tr '|' '\n' | wc -l | tr -d ' ')" = 12 ] && ok "a deploy that fails deletes none" || bad "rc=$rc dumps: $(dumps)"
/bin/sleep 1; deploy v2
[ "$rc" = 0 ] && [ "$(dumps)" = "old 04|old 05|old 06|old 07|old 08|old 09|old 10|old 11|schema v1|schema v1|" ] && ok "one that goes through deletes the older ones" || bad "rc=$rc dumps: $(dumps)"

echo "== no backend is running (its container keeps failing): the new image takes the dump"
store; : > "$T/backends"; deploy v2
[ "$rc" = 0 ] && [ "$(dumps)" = "schema v1|" ] && [ -n "$(line_of '^run --rm --no-deps -T backend bench .* backup ')" ] && ok "dumped by a one-off container, deployed" || bad "rc=$rc dumps: $(dumps) $(tail -n 3 "$T/out")"

echo "== the deploy stops before the new image has replayed the extensions: the old release keeps its apps.txt"
apps_txt() { tr '\n' ' ' < "$T/bench/sites/apps.txt"; }
leftover() { find "$T/bench/sites" -name '*before-deploy*'; }
all="frappe erpnext crm ffl_core ffl_integrations ffl_woo_sync ext_hello "
store; FAKE_FAILS='run --rm --no-deps -T backend true' deploy v2
[ "$rc" = 1 ] && [ "$(apps_txt)" = "$all" ] && ok "the replay refuses an extension: apps.txt still names it" || bad "rc=$rc apps.txt: $(apps_txt)"
[ -z "$(leftover)" ] && [ "$(cat "$T/backends")" = "c0 reg/pos:v1" ] && ok "no copy left behind, old backend serving" || bad "left: $(leftover) $(cat "$T/backends")"
store; FAKE_HUP=1 deploy v2
[ "$rc" != 0 ] && [ "$(apps_txt)" = "$all" ] && ok "the SSH session drops: the same" || bad "rc=$rc apps.txt: $(apps_txt)"
store; FAKE_FAILS='exec -T backend cp *' deploy v2
[ "$rc" != 0 ] && [ "$(apps_txt)" = "$all" ] && [ -z "$(line_of configurator)" ] && ok "no copy can be made (full disk): stopped before apps.txt is rewritten" || bad "rc=$rc apps.txt: $(apps_txt)"
store; deploy v2
[ "$rc" = 0 ] && [ "$(apps_txt)" = "$all" ] && [ -z "$(leftover)" ] && ok "a deploy that goes through leaves the new image's apps.txt and no copy" || bad "rc=$rc apps.txt: $(apps_txt) left: $(leftover)"

echo "== the image of the last release that went through stays for a rollback, whatever failed since"
pos_images() { sed -n 's/^reg\/pos:\([^ ]*\) .*/\1/p' "$T/images" | tr '\n' ' '; }
store; deploy v2; deploy v3
[ "$rc" = 0 ] && [ "$(pos_images)" = "v2 v3 " ] && ok "no failure: the release this one replaced" || bad "rc=$rc images: $(pos_images)"
store; FAKE_FAILS='*bench*migrate' deploy v2; deploy v2
[ "$rc" = 0 ] && [ "$(pos_images)" = "v1 v2 " ] && ok "v2 fails at its migrate and is deployed again: v1 stays" || bad "rc=$rc images: $(pos_images)"
deploy v3
[ "$rc" = 0 ] && [ "$(pos_images)" = "v2 v3 " ] && ok "and goes with the next release that goes through" || bad "rc=$rc images: $(pos_images)"
store; FAKE_FAILS='pull backend' deploy v2; deploy v3
[ "$rc" = 0 ] && grep -qx 'reg/pos:v1 .*' "$T/images" && ok "v2 fails before the swap, then v3 is deployed: v1 stays" || bad "rc=$rc images: $(pos_images)"
store; sed "s/^CUSTOM_TAG=.*/CUSTOM_TAG=v2/" "$T/prod/.env" > "$T/env" && mv "$T/env" "$T/prod/.env"; deploy v3
[ "$rc" = 0 ] && grep -qx 'reg/pos:v1 .*' "$T/images" && ok "the first deploy with this record, .env already ahead of the containers: what runs stays" || bad "rc=$rc images: $(pos_images)"

echo "== the extension agent and a deploy never work at the same time"
store; deploy v2
[ "$rc" = 0 ] && grep -qx '(agent lock held)' "$T/log" && ! grep -qx '(agent lock free)' "$T/log" && ok "the deploy holds the agent's lock while it migrates" || bad "rc=$rc $(grep '(agent' "$T/log")"
store; mkdir -p "$T/home"
name="$(HOME="$T/home" bash -c 'set -eu; PROJECT="${COMPOSE_PROJECT_NAME:-gunstore}"; '"$(grep '^LOCK=' "$HERE/../ext-agent.sh")"'; echo "$LOCK"')"
ln -s "$T/agent.lock" "$name"; DEFAULT_LOCK="HOME=$T/home" deploy v2
[ "$rc" = 0 ] && grep -qx '(agent lock held)' "$T/log" && ! grep -qx '(agent lock free)' "$T/log" && ok "the file ext-agent.sh locks when nobody names one" || bad "rc=$rc $name: $(grep '(agent' "$T/log")"
store; rm "$T/agent.lock"; deploy v2
[ "$rc" = 0 ] && [ ! -e "$T/agent.lock" ] && ok "a host without the agent: deployed, no lock file made" || bad "rc=$rc: $(cat "$T/out")"
store
(exec 8<"$T/agent.lock"; PATH="$T/bin:$PATH" flock -n 8; : > "$T/agent.up"; /bin/sleep 2; echo "(agent done)" >> "$T/log") &
until [ -e "$T/agent.up" ]; do /bin/sleep 0.1; done
deploy v2; wait
[ "$rc" = 0 ] && [ -n "$(line_of '^(agent done)')" ] && [ "$(line_of '^(agent done)')" -lt "$(line_of '^pull backend')" ] && ok "an agent at work: the deploy starts when it is done" || bad "rc=$rc $(head -n 5 "$T/log")"

echo "== an extension being installed or upgraded is finished first"
store; printf '%s\n' "waiting to restart for ext_hello" "ext_hello is Upgrading" > "$T/busy"; deploy v2
[ "$rc" = 0 ] && [ "$(grep -c 'waiting for an extension job: "' "$T/out")" = 2 ] && ok "deployed once the pipeline is free" || bad "rc=$rc: $(cat "$T/out")"
[ "$(line_of '^(agent lock free)')" -lt "$(line_of '^pull backend')" ] && ok "waits before anything changes, with the lock free for the agent" || bad "$(cat "$T/log")"
[ "$(line_of 'registry.reset_stale_jobs')" -lt "$(line_of '^pull backend')" ] && ok "a job that died is settled, as Refresh on the page does" || bad "no reset_stale_jobs"
store; printf '%s\n' - "ext_hello is Staged" > "$T/busy"; deploy v2
free="$(line_of '^(agent lock free)')"
[ "$rc" = 0 ] && [ -n "$free" ] && [ "$(line_of '^run --rm')" -lt "$free" ] && [ "$free" -lt "$(line_of '^up -d --no-deps websocket')" ] && ok "a job that started meanwhile: waited for before its worker is replaced" || bad "rc=$rc free=$free $(cat "$T/log")"
store; printf '%s\n' "ext_hello is Staged" "ext_hello is Staged" > "$T/busy"; EXT_WAIT=0 deploy v2
[ "$rc" = 0 ] && grep -q '^!! deploying although an extension job has not finished: "ext_hello is Staged"' "$T/out" && ok "one that never ends: said loudly, then deployed" || bad "rc=$rc: $(cat "$T/out")"
store; FAKE_FAILS='*sideload.pipeline_busy' deploy v2
[ "$rc" = 0 ] && ok "a release without that function: deployed" || bad "rc=$rc: $(cat "$T/out")"

echo; echo "auto-deploy: $pass passed, $fail failed"
[ "$fail" = 0 ]
