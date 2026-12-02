#!/usr/bin/env bash
# auto_deploy.sh's roll_backend against a fake compose wrapper and a fake docker — no docker, no ssh.
#   deploy/prod/tests/test_roll_backend.sh
# One backend running: a second one is started next to it, and the old one is stopped only once the
# new one has finished its replay and answers ping. A new one that never answers (or dies) is
# removed and the old one keeps serving, with a non-zero status. No backend (or several): a plain
# start, nothing stopped.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../auto_deploy.sh"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "  ✔ $*"; }
bad() { fail=$((fail + 1)); echo "  ✘ $*"; }

sed -n '/^roll_backend() {$/,/^}$/p' "$SCRIPT" > "$T/fn.sh"
grep -q '^roll_backend() {$' "$T/fn.sh" || { echo "roll_backend not found in auto_deploy.sh"; exit 1; }

# fake up.sh: `ps -q backend` lists $T/ps; scaling to 2 adds container "new"; every call logged
cat > "$T/up.sh" <<'SH'
#!/usr/bin/env bash
echo "up $*" >> "$FAKE_LOG"
case "$*" in
	"ps -q backend") cat "$FAKE_PS" ;;
	*"--scale backend=2 backend") echo new >> "$FAKE_PS" ;;
esac
SH
# fake docker: the new container is ready after $FAKE_READY_AFTER probes ("never" = never);
# FAKE_DIES=1: it stops running
cat > "$T/docker" <<'SH'
#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
case "$*" in
	"exec new test -f "*|"exec new curl "*)
		n=$(($(cat "$FAKE_N" 2>/dev/null || echo 0) + 1)); echo "$n" > "$FAKE_N"
		[ "$FAKE_READY_AFTER" != never ] && [ "$n" -ge "$FAKE_READY_AFTER" ] ;;
	"inspect -f {{.State.Running}} new") [ -n "${FAKE_DIES-}" ] && echo false || echo true ;;
	logs*) echo "fake log line" ;;
esac
SH
chmod +x "$T/up.sh" "$T/docker"

run() {   # run <containers running now, space-separated>; status in $rc, output in $T/out
	: > "$T/log"; rm -f "$T/n"
	printf '%s\n' $1 > "$T/ps"; [ -n "$1" ] || : > "$T/ps"
	rc=0
	PATH="$T:$PATH" FAKE_LOG="$T/log" FAKE_PS="$T/ps" FAKE_N="$T/n" FAKE_READY_AFTER="${FAKE_READY_AFTER:-3}" \
		UP="$T/up.sh" SITE=pos.example.com \
		bash -c 'set -euo pipefail; sleep() { :; }; source "$0"; roll_backend' "$T/fn.sh" > "$T/out" 2>&1 || rc=$?
}
calls() { grep -c -- "$1" "$T/log" || true; }

echo "== one backend running: the new one starts next to it, the old one goes once the new one answers"
run "old"
[ "$rc" = 0 ] && ok "exit 0" || bad "exit $rc: $(cat "$T/out")"
[ "$(calls 'up up -d --no-deps --no-recreate --scale backend=2 backend')" = 1 ] && ok "scaled to two, old kept (--no-recreate)" || bad "no scale-up: $(cat "$T/log")"
order="$(grep -nE 'docker (exec new curl|stop -t [0-9]+ old|rm old)' "$T/log" | cut -d: -f2- | sed -E 's/ -sf .*//; s/ -t [0-9]+//' | uniq | tr '\n' '|')"
[ "$order" = "docker exec new curl|docker stop old|docker rm old|" ] && ok "ping answered, then old stopped, then removed" || bad "order: $order"
[ "$(calls 'docker rm -f new')" = 0 ] && ok "new one kept" || bad "new one removed"

echo "== the new backend never answers: removed, old untouched, non-zero"
FAKE_READY_AFTER=never run "old"
[ "$rc" != 0 ] && ok "non-zero ($rc)" || bad "exit 0 although the new backend never answered"
[ "$(calls 'docker stop')" = 0 ] && [ "$(calls 'docker rm old')" = 0 ] && ok "old backend not stopped" || bad "old stopped: $(cat "$T/log")"
[ "$(calls 'docker rm -f new')" = 1 ] && ok "new one removed" || bad "new one left: $(cat "$T/log")"
grep -q 'fake log line' "$T/out" && ok "its log is shown" || bad "no log shown: $(cat "$T/out")"

echo "== the new backend dies while starting: given up at once, removed, old untouched"
FAKE_READY_AFTER=never FAKE_DIES=1 run "old"
[ "$rc" != 0 ] && [ "$(calls 'docker stop')" = 0 ] && [ "$(calls 'docker rm -f new')" = 1 ] && ok "removed, old untouched" || bad "rc=$rc $(cat "$T/log")"
[ "$(calls 'inspect -f')" = 1 ] && ok "no waiting on a dead container" || bad "inspected $(calls 'inspect -f') times"

echo "== no backend running (first start) / two running: a plain start, nothing stopped"
for state in "" "a b"; do
	run "$state"
	[ "$rc" = 0 ] && [ "$(calls 'up up -d --no-deps backend')" = 1 ] && [ "$(calls 'scale')" = 0 ] && [ "$(calls 'docker stop')" = 0 ] \
		&& ok "'$state': plain up -d backend" || bad "'$state': rc=$rc $(cat "$T/log")"
done

echo; echo "passed $pass, failed $fail"
[ "$fail" = 0 ]
