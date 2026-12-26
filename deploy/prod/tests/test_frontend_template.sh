#!/usr/bin/env bash
# The frontend's nginx template (deploy/prod/nginx/frappe.conf.template, mounted by
# deploy/prod/compose.frontend.yaml) against an image — no stack, under a minute.
#   deploy/prod/tests/test_frontend_template.sh <image>
# · the committed template is exactly the image's frappe_docker template run through
#   render-template.py (an upstream change to the template fails here, not in production)
# · rendered with the frontend's environment it passes `nginx -t`, and backend / websocket are
#   resolved per request (no upstream block left, Docker's resolver set)
# · with the settings of compose.frontend.yaml the host proxy's scheme and visitor address are believed
set -euo pipefail
IMAGE="${1:?usage: test_frontend_template.sh <image>}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NGX="$(cd "$HERE/../nginx" && pwd)"
PLATFORM="${EXT_TEST_PLATFORM---platform linux/amd64}"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "  ✔ $*"; }
bad() { fail=$((fail + 1)); echo "  ✘ $*"; }

echo "== the committed template is the image's, rendered"
docker run --rm $PLATFORM --entrypoint cat "$IMAGE" /templates/nginx/frappe.conf.template > "$T/upstream"
if python3 "$NGX/render-template.py" < "$T/upstream" > "$T/rendered" 2> "$T/err"; then
	diff -u "$NGX/frappe.conf.template" "$T/rendered" > "$T/diff" && ok "identical" \
		|| bad "differs — regenerate: docker run --rm --entrypoint cat <image> /templates/nginx/frappe.conf.template | deploy/prod/nginx/render-template.py > deploy/prod/nginx/frappe.conf.template"$'\n'"$(cat "$T/diff")"
else
	bad "render-template.py refused the image's template: $(cat "$T/err")"
fi
grep -q '^upstream ' "$NGX/frappe.conf.template" && bad "an upstream block is left (resolved once at start)" || ok "no upstream block"
grep -q '^resolver 127.0.0.11 ' "$NGX/frappe.conf.template" && ok "Docker's resolver" || bad "no resolver line"
[ "$(grep -c 'proxy_pass  *http://\$' "$NGX/frappe.conf.template")" = 2 ] && ok "both proxy_pass go through a variable" || bad "proxy_pass lines: $(grep proxy_pass "$NGX/frappe.conf.template")"

echo "== rendered by the image's nginx-entrypoint.sh, nginx -t accepts it"
# The entrypoint ends in `exec nginx -g ...`; stop short of that and test the config it wrote.
# Docker's resolver only answers on a compose network, so the names are left to the variable.
out="$(docker run --rm $PLATFORM -v "$NGX/frappe.conf.template:/templates/nginx/frappe.conf.template:ro" \
	-e BACKEND=backend:8000 -e SOCKETIO=websocket:9000 -e FRAPPE_SITE_NAME_HEADER=pos.example.com \
	--entrypoint bash "$IMAGE" -c 'sed "s/^exec nginx .*/nginx -t \&\& echo NGINX_T_OK/" /usr/local/bin/nginx-entrypoint.sh > /tmp/e.sh && bash /tmp/e.sh && grep -c "set \$backend_upstream backend:8000;" /etc/nginx/conf.d/frappe.conf' 2>&1)" || true
grep -q NGINX_T_OK <<<"$out" && ok "nginx -t" || bad "nginx -t failed: $out"
grep -qx 1 <<<"$out" && ok "BACKEND substituted into the variable" || bad "BACKEND not substituted: $out"

echo "== behind the host's TLS proxy, a browser's https socket.io request gets through"
# The frontend's own TRUST_UPSTREAM_FORWARDED_PROTO, from compose.frontend.yaml. Off, nginx takes the
# request for http and answers the browser's https Origin with 403: realtime never connects.
trust="$(sed -n 's/^ *TRUST_UPSTREAM_FORWARDED_PROTO: *"\{0,1\}\([a-z]*\)"\{0,1\}$/\1/p' "$HERE/../compose.frontend.yaml")"
codes="$(docker run --rm $PLATFORM -v "$NGX/frappe.conf.template:/templates/nginx/frappe.conf.template:ro" \
	-e BACKEND=127.0.0.1:1 -e SOCKETIO=127.0.0.1:1 -e FRAPPE_SITE_NAME_HEADER=pos.example.com \
	-e TRUST_UPSTREAM_FORWARDED_PROTO="$trust" \
	--entrypoint bash "$IMAGE" -c 'sed "s/^exec nginx .*/nginx/" /usr/local/bin/nginx-entrypoint.sh > /tmp/e.sh && bash /tmp/e.sh >/dev/null 2>&1 && sleep 1
		port=$(sed -n "s/^[[:space:]]*listen \([0-9]*\);/\1/p" /etc/nginx/conf.d/frappe.conf | head -1)
		for o in https://pos.example.com https://evil.example.com; do
			curl -s -o /dev/null -w "%{http_code} " -X POST -H "Host: pos.example.com" -H "X-Forwarded-Proto: https" \
				-H "Origin: $o" "http://127.0.0.1:$port/socket.io/?EIO=4&transport=polling"
		done' 2>&1)" || true
read -r own other <<<"$codes"
[ "$trust" = on ] && ok "compose.frontend.yaml trusts the proxy's X-Forwarded-Proto" || bad "compose.frontend.yaml: TRUST_UPSTREAM_FORWARDED_PROTO is '$trust', not on"
[ -n "$own" ] && [ "$own" != 403 ] && ok "same-site https Origin passes ($own: no websocket here)" || bad "same-site https Origin refused: '$codes'"
[ "$other" = 403 ] && ok "another site's Origin is still refused" || bad "another site's Origin not refused: '$codes'"

echo "== the backend is told the visitor's address, not the host proxy's"
# The frontend's own UPSTREAM_REAL_IP_*, from compose.frontend.yaml. The proxy on the host arrives from the
# Docker bridge gateway, never from 127.0.0.1 (the image's default): 127.0.0.2 stands for it here.
real="$(sed -n 's/^ *\(UPSTREAM_REAL_IP_[A-Z]*\): *"\{0,1\}\([^" ]*\)"\{0,1\}$/-e \1=\2/p' "$HERE/../compose.frontend.yaml" | tr '\n' ' ')"
seen="$(docker run --rm $PLATFORM -v "$NGX/frappe.conf.template:/templates/nginx/frappe.conf.template:ro" \
	-e BACKEND=127.0.0.1:8001 -e SOCKETIO=127.0.0.1:1 -e FRAPPE_SITE_NAME_HEADER=pos.example.com $real \
	--entrypoint bash "$IMAGE" -c 'sed "s/^exec nginx .*/nginx/" /usr/local/bin/nginx-entrypoint.sh > /tmp/e.sh && bash /tmp/e.sh >/dev/null 2>&1
		python3 -c "
import http.server
class H(http.server.BaseHTTPRequestHandler):
	def do_GET(self):
		self.send_response(200); self.end_headers(); self.wfile.write(self.headers[\"X-Forwarded-For\"].encode() + b\" \")
	def log_message(self, *a): pass
http.server.HTTPServer((\"127.0.0.1\", 8001), H).serve_forever()" &
		port=$(sed -n "s/^[[:space:]]*listen \([0-9]*\);/\1/p" /etc/nginx/conf.d/frappe.conf | head -1)
		for xff in "203.0.113.9" "198.51.100.7, 203.0.113.9"; do
			curl -s --retry 20 --retry-delay 1 --retry-all-errors -f --interface 127.0.0.2 -H "Host: pos.example.com" -H "X-Forwarded-For: $xff" "http://127.0.0.1:$port/api/method/ping"
		done' 2>&1)" || true
read -r one forged <<<"$seen"
[ "$one" = 203.0.113.9 ] && ok "X-Forwarded-For from the proxy reaches the backend" || bad "the backend saw '$one', not 203.0.113.9 ('$seen')"
[ "$forged" = 203.0.113.9 ] && ok "an address the visitor put in front of it does not count" || bad "the backend saw '$forged' ('$seen')"

echo; echo "passed $pass, failed $fail"
[ "$fail" = 0 ]
