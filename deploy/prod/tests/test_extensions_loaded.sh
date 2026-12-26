#!/usr/bin/env bash
# auto_deploy.sh keeps the extensions loaded — against a fake compose wrapper, no docker, no ssh.
#   deploy/prod/tests/test_extensions_loaded.sh
# The 1.9.0 deploy ended with a bare `up -d`, which ran configurator again (`ls -1 apps >
# sites/apps.txt`) after every container had replayed the extensions into apps.txt: no store loaded
# its extensions. Here: the end of a deploy starts every service but configurator; a declared
# extension missing from apps.txt is found, replayed once, and a deploy that still misses one fails.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../auto_deploy.sh"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "  ✔ $*"; }
bad() { fail=$((fail + 1)); echo "  ✘ $*"; }

fn() {   # fn <name>: the function's definition from auto_deploy.sh
	sed -n "/^$1() {\$/,/^}\$/p" "$SCRIPT"
	grep -q "^$1() {\$" "$SCRIPT" || { echo "$1 not found in auto_deploy.sh" >&2; exit 1; }
}

echo "== the end of a deploy never runs configurator again"
fn start_the_rest > "$T/rest.sh"
cat > "$T/up.sh" <<'SH'
#!/usr/bin/env bash
echo "up $*" >> "$FAKE_LOG"
[ "$*" = "config --services" ] && printf '%s\n' configurator backend frontend queue-short cron
exit 0
SH
chmod +x "$T/up.sh"
: > "$T/log"
FAKE_LOG="$T/log" UP="$T/up.sh" bash -c 'set -euo pipefail; source "$0"; start_the_rest' "$T/rest.sh"
started="$(grep '^up up -d' "$T/log" || true)"
[ "$started" = "up up -d --no-deps backend frontend queue-short cron" ] && ok "every service but configurator, --no-deps" || bad "started: '$started'"
if grep -nE '^\s*"\$UP" up -d\s*$' "$SCRIPT" >/dev/null; then bad "auto_deploy.sh has a bare \"\$UP\" up -d again (reruns configurator)"; else ok "no bare up -d in auto_deploy.sh"; fi

echo "== a declared extension missing from apps.txt is named"
fn missing_extensions | sed "s#/home/frappe/frappe-bench/sites/#$T/sites/#" > "$T/missing.sh"
mkdir -p "$T/sites"
cat > "$T/up_exec.sh" <<'SH'
#!/usr/bin/env bash
# `exec -T backend python3 -c <code>` runs the code here
[ "$1 $2 $3" = "exec -T backend" ] || exit 9
shift 3; exec "$@"
SH
chmod +x "$T/up_exec.sh"
missing() { UP="$T/up_exec.sh" bash -c 'set -euo pipefail; source "$0"; missing_extensions' "$T/missing.sh"; }
printf '%s\n' frappe erpnext ffl_core osa_ai > "$T/sites/apps.txt"
echo '{"schema": 1, "extensions": {"osa_ai": {"version": "1.0.0"}, "osa_range": {"version": "0.5.1"}, "osa_consignment": {"version": "1.3.7"}}}' > "$T/sites/extensions.json"
[ "$(missing)" = "osa_consignment osa_range" ] && ok "the two not in apps.txt" || bad "got '$(missing)'"
printf '%s\n' frappe osa_ai osa_range osa_consignment > "$T/sites/apps.txt"
[ -z "$(missing)" ] && ok "none when all are there" || bad "got '$(missing)'"
rm "$T/sites/extensions.json"
[ -z "$(missing)" ] && ok "none on a store without extensions.json" || bad "got '$(missing)'"

echo "== ensure_extensions_loaded replays once, and fails if that did not help"
fn ensure_extensions_loaded > "$T/ensure.sh"
ensure() {   # ensure <answers of missing_extensions, one per call, '-' = none>; rc in $rc, reloads in $T/reloads
	printf '%s\n' "$@" > "$T/answers"; : > "$T/reloads"; rc=0
	ANSWERS="$T/answers" RELOADS="$T/reloads" bash -c '
		set -euo pipefail
		missing_extensions() { local a; a="$(head -n 1 "$ANSWERS")"; sed -i.bak 1d "$ANSWERS"; [ "$a" = - ] || echo "$a"; }
		reload_extensions() { echo reload >> "$RELOADS"; }
		source "$0"; ensure_extensions_loaded' "$T/ensure.sh" > "$T/out" 2>&1 || rc=$?
}
ensure -
[ "$rc" = 0 ] && [ ! -s "$T/reloads" ] && ok "all loaded: no replay" || bad "rc=$rc reloads=$(wc -l < "$T/reloads")"
ensure osa_ai -
[ "$rc" = 0 ] && [ "$(wc -l < "$T/reloads" | tr -d ' ')" = 1 ] && grep -q '!! extensions declared but not in sites/apps.txt (not loaded): osa_ai' "$T/out" \
	&& ok "missing: one replay, said loudly, then fine" || bad "rc=$rc out=$(cat "$T/out")"
ensure osa_ai osa_ai
[ "$rc" = 1 ] && grep -q '!! still not loaded after the replay: osa_ai' "$T/out" && ok "still missing: the deploy fails" || bad "rc=$rc out=$(cat "$T/out")"

echo "== the replay waits for every process it restarts, and stops the deploy when one never comes back"
{ fn wait_for_replay; fn reload_extensions; } > "$T/reload.sh"
cat > "$T/up_marks.sh" <<'SH'
#!/usr/bin/env bash
# each service's replay marker is $T/marks/<service>: gone with rm, back after a restart (not for $FAKE_STUCK)
echo "$*" >> "$FAKE_LOG"
case "$*" in
	*ext-reload.sh*) [ -z "${FAKE_RELOAD_FAILS-}" ] ;;
	"exec -T "*" rm -f "*) rm -f "$FAKE_MARKS/$3" ;;
	"exec -T "*" test -f "*) test -f "$FAKE_MARKS/$3" ;;
	restart*) for s; do case "$s" in restart|-t|60|"${FAKE_STUCK-}") ;; *) : > "$FAKE_MARKS/$s" ;; esac; done ;;
esac
SH
chmod +x "$T/up_marks.sh"
reload() {
	rm -rf "$T/marks"; mkdir "$T/marks"; touch "$T"/marks/{backend,queue-short,queue-long,scheduler,frontend}; : > "$T/log"; rc=0
	FAKE_LOG="$T/log" FAKE_MARKS="$T/marks" UP="$T/up_marks.sh" SITE=pos.example.com MARK=/home/frappe/frappe-bench/.ext-replay.done \
		bash -c 'set -euo pipefail; sleep() { :; }; source "$0"; reload_extensions' "$T/reload.sh" > "$T/out" 2>&1 || rc=$?
}
line_of() { { grep -n -m1 -- "$1" "$T/log" || true; } | cut -d: -f1; }
reload
[ "$rc" = 0 ] && ! grep -q '^restart backend' "$T/log" && [ -n "$(line_of 'clear-cache')" ] && ok "reloaded in place" || bad "rc=$rc $(cat "$T/log")"
FAKE_RELOAD_FAILS=1 reload
restart="$(line_of '^restart backend')"; waited="$(line_of '^exec -T backend test -f ')"; cleared="$(line_of 'clear-cache')"
[ "$rc" = 0 ] && [ -n "$waited" ] && [ "$restart" -lt "$waited" ] && [ "$waited" -lt "$cleared" ] && ok "backend restarted instead: its replay is awaited before bench runs in it" || bad "rc=$rc restart=$restart waited=$waited clear-cache=$cleared"
FAKE_STUCK=queue-long reload
[ "$rc" = 1 ] && grep -q '!! queue-long never finished its extension replay' "$T/out" && [ -z "$(line_of 'clear-cache')" ] && ok "queue-long never finishes: named, and the deploy fails" || bad "rc=$rc $(cat "$T/out")"

echo "test_extensions_loaded: $pass passed, $fail failed"
[ "$fail" = 0 ]
