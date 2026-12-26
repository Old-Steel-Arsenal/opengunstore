#!/usr/bin/env bash
# scripts/prod_bootstrap.sh against a fake compose wrapper — no docker, no ssh.
#   deploy/prod/tests/test_prod_bootstrap.sh
# bench writes every command line to logs/bench.log, and `ps` on the host shows it: neither password
# may be in one. frappe asks for the MariaDB root password, then the Administrator's, on stdin.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "  ✔ $*"; }
bad() { fail=$((fail + 1)); echo "  ✘ $*"; }

mkdir -p "$T/scripts" "$T/deploy/prod"
cp "$HERE/../../../scripts/prod_bootstrap.sh" "$T/scripts/"
printf '%s\n' FRAPPE_SITE_NAME_HEADER=pos.example.com 'DB_PASSWORD=db $root "pw"' > "$T/deploy/prod/.env"
cat > "$T/deploy/prod/up.sh" <<'SH'
#!/usr/bin/env bash
F="$(cd "$(dirname "$0")/../.." && pwd)"
echo "$*" >> "$F/log"
case "$*" in
	*" doctor") [ -e "$F/site" ] ;;
	*" new-site "*) cat > "$F/stdin"; : > "$F/site" ;;
esac
SH
chmod +x "$T/deploy/prod/up.sh"
bootstrap() { : > "$T/log"; rm -f "$T/stdin"; rc=0; ADMIN_PASSWORD='admin %s\n pw' bash "$T/scripts/prod_bootstrap.sh" > "$T/out" 2>&1 </dev/null || rc=$?; }

echo "== a new site"
bootstrap
[ "$rc" = 0 ] && grep -q '^exec -T backend bench new-site pos.example.com .*--install-app erpnext' "$T/log" && ok "created" || bad "rc=$rc: $(cat "$T/out" "$T/log")"
! grep -q 'root "pw"\|admin %s' "$T/log" "$T/out" && ok "no password on a command line or in the output" || bad "$(grep -h 'pw' "$T/log" "$T/out")"
[ "$(cat "$T/stdin")" = "$(printf '%s\n' 'db $root "pw"' 'admin %s\n pw')" ] && ok "both on stdin, MariaDB root first" || bad "stdin: $(cat "$T/stdin")"
echo "== the site exists already"
bootstrap
[ "$rc" = 0 ] && ! grep -q new-site "$T/log" && grep -q 'install-app ffl_core' "$T/log" && ok "kept; the apps are installed as before" || bad "rc=$rc: $(cat "$T/log")"

echo; echo "prod-bootstrap: $pass passed, $fail failed"
[ "$fail" = 0 ]
