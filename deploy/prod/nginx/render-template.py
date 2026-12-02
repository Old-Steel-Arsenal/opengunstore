#!/usr/bin/env python3
"""frappe_docker's nginx template -> ours: the backend and websocket looked up per request.

    render-template.py < /templates/nginx/frappe.conf.template > deploy/prod/nginx/frappe.conf.template

Upstream resolves `backend` and `websocket` once, when nginx starts, so every time a deploy
recreated those containers (new IPs) the frontend had to be restarted too, and with two
backend containers (a rolling swap) it would only ever see one. Here both go through Docker's
DNS (127.0.0.11) at request time, cached 1 s; a refused connection to one address is retried on
the next (proxy_next_upstream's default). Nothing else in the template changes: the CI test
deploy/prod/tests/test_frontend_template.sh renders the image's template through this script
and fails when the committed file differs, so an upstream template change cannot drift past us.
"""
import re
import sys

src = sys.stdin.read()
out, n = re.subn(
	r"upstream backend-server \{\n\tserver \$\{BACKEND\} fail_timeout=0;\n\}\n\n"
	r"upstream socketio-server \{\n\tserver \$\{SOCKETIO\} fail_timeout=0;\n\}\n",
	"# Docker's DNS, asked per request and cached 1 s: a recreated or added backend / websocket\n"
	"# container is found without restarting nginx (deploy/prod/nginx/render-template.py).\n"
	"resolver 127.0.0.11 valid=1s ipv6=off;\n",
	src,
)
for upstream, var, env in (("socketio-server", "socketio_upstream", "SOCKETIO"), ("backend-server", "backend_upstream", "BACKEND")):
	out, k = re.subn(
		rf"(\n(\t+)proxy_pass\s+)http://{upstream};",
		rf"\n\2set ${var} ${{{env}}};\1http://${var};",
		out,
	)
	n += k
if n != 3:
	sys.exit(f"render-template.py: expected 3 substitutions in the upstream template, made {n} — it changed; update this script")
sys.stdout.write(out)
