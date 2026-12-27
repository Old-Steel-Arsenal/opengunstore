#!/usr/bin/env bash
# Roll out a released image tag on the server. Whatever deploys the store calls it
# over SSH (a deploy pipeline of your own, or a person); this repo runs no deploy job.
# Pull the image first (`CUSTOM_TAG=<tag> ./deploy/prod/up.sh pull backend`) so a tag with no
# image stops before .env changes:
#   ./deploy/prod/auto_deploy.sh <image-tag>
# Only the CUSTOM_TAG line of .env is touched; secrets in .env are left alone.
set -euo pipefail

TAG="${1:?usage: auto_deploy.sh <image-tag>}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$HERE/.env"
UP="$HERE/up.sh"

[ -f "$ENV_FILE" ] || { echo "Missing $ENV_FILE on server"; exit 1; }
SITE="$(grep '^FRAPPE_SITE_NAME_HEADER=' "$ENV_FILE" | head -1 | cut -d= -f2-)"
: "${SITE:?FRAPPE_SITE_NAME_HEADER not found in .env}"

# The extension agent (ext-agent.sh) restarts the same containers and migrates as well: its lock is ours
# until this script ends. No lock file: no agent has run on this host.
#   LOCK      the agent's flock file, as in ext-agent.sh
#   EXT_WAIT  seconds to wait for extension jobs in all (default 1800: an older job counts as dead)
AGENT_LOCK="${LOCK:-$(echo ~)/.ext-agent-${COMPOSE_PROJECT_NAME:-gunstore}.lock}"
if command -v flock >/dev/null 2>&1 && [ -r "$AGENT_LOCK" ]; then exec 9<"$AGENT_LOCK"; else AGENT_LOCK=""; fi
agent_lock() { [ -z "$AGENT_LOCK" ] || flock "$@" 9; }
EXT_WAIT_UNTIL=$((SECONDS + ${EXT_WAIT:-1800}))
# Replacing the containers kills an extension job half way. The agent needs the lock to finish one, so it
# is given back while we wait.
wait_for_extensions() {
	local busy
	while :; do
		busy="the extension agent is at work"
		if agent_lock -w 60; then
			busy="$("$UP" exec -T backend bench --site "$SITE" execute ffl_core.extensions.sideload.pipeline_busy 2>/dev/null | tail -n 1)" || busy=""
			[ -n "$busy" ] || return 0
		fi
		if [ "$SECONDS" -ge "$EXT_WAIT_UNTIL" ]; then
			echo "!! deploying although an extension job has not finished: $busy"
			return 0
		fi
		echo "==> waiting for an extension job: $busy"
		agent_lock -u
		"$UP" exec -T backend bench --site "$SITE" execute ffl_core.extensions.registry.reset_stale_jobs >/dev/null 2>&1 || true
		sleep 10
	done
}

echo "==> rolling out $TAG to $SITE"
wait_for_extensions
# The images of this host's stacks (the POS and its services, the MCP servers) as compose resolves
# them from .env and mcp/.env right now.
stack_images() {
	"$UP" config --images
	env -u COMPOSE_PROJECT_NAME docker compose -f "$HERE/mcp/compose.yaml" --env-file "$HERE/mcp/.env" config --images 2>/dev/null || true
}
# What prune_images (at the end) keeps, so a rollback needs no download: what .env names now and what the
# last deploy that went through ran. The two differ after a failed one. No record yet: what runs now.
LAST_GOOD="$HERE/.last-good-images"
[ -s "$LAST_GOOD" ] || docker ps --format '{{.Image}}' > "$LAST_GOOD" || true
KEEP_IMAGES="$(stack_images 2>/dev/null || true; cat "$LAST_GOOD" || true)"
sed -i "s|^CUSTOM_TAG=.*|CUSTOM_TAG=${TAG}|" "$ENV_FILE"

# Only the POS image: `pull` with no service also pulls the floating mariadb / redis / ofelia tags,
# and a new upstream build of one of them made `up -d` recreate the database (and empty the cache)
# in the middle of a POS release. Those are upgraded on purpose, in a window of their own.
"$UP" pull backend

echo "==> waiting for db healthy"
for _ in $(seq 1 24); do
	"$UP" ps 2>/dev/null | grep -q "(healthy)" && break
	sleep 5
done
# The entrypoint replays the extension layer (docs/self-hosting.md#extensions) before it hands over
# to the service; a bench command exec'd into the container must not overtake it.
# Worst case ≈ N extensions × ~40 s compile in the one container that holds the
# lock, plus the others' cached passes — 10 minutes covers a handful.
#   wait_for_replay [service, default backend]
wait_for_replay() {
	local svc="${1:-backend}"
	for _ in $(seq 1 120); do
		"$UP" exec -T "$svc" test -f /home/frappe/frappe-bench/.ext-replay.done </dev/null 2>/dev/null && return 0
		sleep 5
	done
	echo "!! $svc never finished its extension replay (10 min). Last log lines:"
	"$UP" logs --tail=50 "$svc" || true
	return 1
}

# The extension layer is prepared by the NEW image while the old release keeps serving: the
# configurator writes sites/apps.txt for the new image, then a one-off container of it runs the
# entrypoint, whose replay compiles what the new core needs (a new ffl_core version rebuilds every
# extension, ~40 s each) and writes the stamps. The containers `up -d` starts next find the
# stamps current and take the cached pass (~3 s), so the site is down for a start, not a build.
# `run` gives the container no service alias: nothing routes requests to it.
echo "==> preparing the extension layer with the new image (old release still serving)"
# From the configurator to the end of that replay apps.txt names no extension, and the old release would
# run without them from its next cache clear: a deploy that stops in between puts the file back.
APPS_TXT=/home/frappe/frappe-bench/sites/apps.txt
APPS_TXT_WAS=/home/frappe/frappe-bench/sites/.apps.txt.before-deploy
if "$UP" exec -T backend true >/dev/null 2>&1; then
	"$UP" exec -T backend cp "$APPS_TXT" "$APPS_TXT_WAS"
	trap '"$UP" exec -T backend mv -f "$APPS_TXT_WAS" "$APPS_TXT" >/dev/null 2>&1 || true' EXIT
fi
"$UP" up -d --no-deps configurator
"$UP" run --rm --no-deps -T backend true
trap - EXIT
"$UP" exec -T backend rm -f "$APPS_TXT_WAS" >/dev/null 2>&1 || true

# The backend is swapped, not stopped: a second backend container of the new image starts next
# to the old one, and only once it answers is the old one stopped. The frontend resolves
# `backend` through Docker's DNS per request (deploy/prod/nginx/frappe.conf.template) and retries
# a refused connection on the other container, so requests keep being served throughout. Both
# releases answer for those seconds, on the schema the old one left (the migrate comes after,
# as it always did).
roll_backend() {
	local old new
	old="$("$UP" ps -q backend 2>/dev/null || true)"
	if [ "$(wc -w <<<"$old" | tr -d " ")" != 1 ]; then         # nothing to roll from (first start, or a mess): plain start
		"$UP" up -d --no-deps backend
		return
	fi
	"$UP" up -d --no-deps --no-recreate --scale backend=2 backend
	new="$("$UP" ps -q backend | grep -vxF "$old" | head -n 1)"
	[ -n "$new" ] || { echo "!! the new backend container did not start"; return 1; }
	echo "==> new backend ${new:0:12} starting next to ${old:0:12}"
	local ready=""
	for _ in $(seq 1 300); do                         # its replay, then gunicorn answering this site (10 min)
		if docker exec "$new" test -f /home/frappe/frappe-bench/.ext-replay.done 2>/dev/null &&
			docker exec "$new" curl -sf -m 5 -H "Host: $SITE" http://127.0.0.1:8000/api/method/ping >/dev/null 2>&1; then
			ready=1
			break
		fi
		[ "$(docker inspect -f '{{.State.Running}}' "$new" 2>/dev/null)" = true ] || break
		sleep 2
	done
	if [ -z "$ready" ]; then
		echo "!! the new backend never answered; the old one keeps serving. Its last log lines:"
		docker logs --tail=50 "$new" 2>&1 || true
		docker rm -f "$new" >/dev/null 2>&1 || true
		return 1
	fi
	# SIGTERM: gunicorn closes its socket and lets requests in flight finish (30 s graceful timeout).
	docker stop -t 40 "$old" >/dev/null
	docker rm "$old" >/dev/null
	echo "==> backend swapped"
}
# Rolling back a migrate is a restore: dump the database now, with the old release still serving, and
# stop here if that fails. Not in private/backups, where every bench backup deletes what is over a day old.
DUMPS="/home/frappe/frappe-bench/sites/.deploy-backups/$SITE"
dump_database() {
	local file how="exec -T"
	file="$DUMPS/$(date -u +%Y%m%d_%H%M%S)-database.sql.gz"
	"$UP" exec -T backend true >/dev/null 2>&1 || how="run --rm --no-deps -T"         # no backend running: a one-off one
	"$UP" $how backend bench --site "$SITE" backup --backup-path-db "$file"
	echo "==> database dumped to $file (to go back: docs/self-hosting.md, Restore B)"
}
# After a deploy that went through: keep the ten newest. Undoing a release is a deploy too, and it needs the
# dump from before that release.
prune_dumps() {
	"$UP" exec -T backend sh -c 'cd "$0" && ls -1r *-database.sql.gz | tail -n +11 | xargs -r rm -f' "$DUMPS"
}
echo "==> dumping the database"
dump_database

wait_for_extensions                     # one may have started since: its worker is replaced next
# Workers first: they serve no page, so recreating them costs no downtime, and once they run the
# new image no process of the old release is left to write the old assets map back (below).
# queue-catalog (local catalog) is an opt-in compose profile: named only when it runs, since
# naming a service whose profile is off would start it.
optional="$("$UP" ps --services --status running 2>/dev/null | grep -x queue-catalog || true)"
"$UP" up -d --no-deps websocket queue-short queue-long scheduler $optional
echo "==> swapping the backend"
roll_backend
# Then the frontend (it serves the new image's /assets, and its replay only links files). It is
# the one restart left in a code release: nginx's port is published on the host, so the old
# container must go before the new one can bind it (about a second; a proxy that retries refused
# connections hides it, deploy/prod/Caddyfile.example).
"$UP" up -d --no-deps frontend

# A new image can have new asset hashes (bench build isn't deterministic). Each web process keeps
# the merged assets.json in frappe.client_cache under the shared redis-cache key `assets_json`,
# and a backend that started while the old one still served may hold the OLD map: its pages then
# link CSS/JS the new frontend does not have. A redis DEL alone does not reach a gunicorn worker's
# in-process copy (seen on this stack: neither DEL nor SET changed what workers rendered, for the
# copy's 10-minute life). So: delete the key, then reload gunicorn in place (ext-reload.sh: HUP,
# new workers forked, old ones finish their requests — no refused connection), and the new
# workers read the new image's own file. This replaces a FLUSHALL plus a second restart of every
# app container and of the frontend, which was a second outage.
echo "==> refreshing the assets map (DEL assets_json + in-place gunicorn reload)"
"$UP" exec -T redis-cache redis-cli DEL assets_json >/dev/null
if ! "$UP" exec -T backend /usr/local/bin/ext-reload.sh 90; then
	echo "!! in-place reload failed; restarting the backend container instead (a short outage)"
	"$UP" exec -T backend rm -f /home/frappe/frappe-bench/.ext-replay.done >/dev/null 2>&1 || true
	"$UP" restart backend
fi
# Whatever else the stack has (cron, a profile service started by hand): normally nothing to do.
# Never configurator: its command is `ls -1 apps > sites/apps.txt`, which rewrites the apps.txt every
# container shares with the image's own apps only — after they replayed the extensions into it. The
# 1.9.0 deploy did exactly that with a bare `up -d`, and every store's extensions stopped loading
# ("Module OSA AI not found"). ensure_extensions_loaded below catches it if anything else ever does.
start_the_rest() {
	local services
	services="$("$UP" config --services | grep -vx configurator | tr '\n' ' ')"
	[ -z "${services// /}" ] || "$UP" up -d --no-deps $services
}
start_the_rest
echo "==> waiting for the extension replay in backend"
wait_for_replay

# Every extension sites/extensions.json declares must be in sites/apps.txt, or Frappe does not load
# it: its modules are "not found", its hooks never run. A miss is replayed the way ext-agent.sh does
# an upgrade (backend: replay + in-place reload; workers restarted; frontend: replay + nginx reload;
# cache cleared). One still missing after that fails the deploy, loudly.
MARK=/home/frappe/frappe-bench/.ext-replay.done
missing_extensions() {
	"$UP" exec -T backend python3 -c '
import json
sites = "/home/frappe/frappe-bench/sites/"
try:
	declared = json.load(open(sites + "extensions.json")).get("extensions") or {}
except FileNotFoundError:
	declared = {}
loaded = set(open(sites + "apps.txt").read().split())
print(" ".join(sorted(set(declared) - loaded)))
' </dev/null
}
reload_extensions() {
	local svc workers
	"$UP" exec -T backend /usr/local/bin/ext-replay.sh </dev/null
	if ! "$UP" exec -T backend /usr/local/bin/ext-reload.sh 90 </dev/null; then
		"$UP" exec -T backend rm -f "$MARK" </dev/null >/dev/null 2>&1 || true
		"$UP" restart backend
		wait_for_replay
	fi
	workers="queue-short queue-long scheduler $("$UP" ps --services --status running 2>/dev/null | grep -x queue-catalog || true)"
	for svc in $workers; do
		"$UP" exec -T "$svc" rm -f "$MARK" </dev/null >/dev/null 2>&1 || true
	done
	"$UP" restart -t 60 $workers
	for svc in $workers; do wait_for_replay "$svc"; done
	"$UP" exec -T frontend /usr/local/bin/ext-replay.sh </dev/null
	"$UP" exec -T frontend nginx -s reload </dev/null
	"$UP" exec -T backend bench --site "$SITE" clear-cache </dev/null
}
ensure_extensions_loaded() {
	local missing
	missing="$(missing_extensions)"
	if [ -z "$missing" ]; then
		echo "==> every declared extension is loaded"
		return 0
	fi
	echo "!! extensions declared but not in sites/apps.txt (not loaded): $missing — replaying them"
	reload_extensions
	missing="$(missing_extensions)"
	if [ -n "$missing" ]; then
		echo "!! still not loaded after the replay: $missing — the store runs without them. Check the replay log in backend."
		return 1
	fi
	echo "==> extensions loaded again after the replay"
}
ensure_extensions_loaded

# Ensure newly-added apps are installed on the EXISTING site before migrate.
# auto_deploy historically only migrated, but an app freshly baked into the image
# (e.g. ffl_woo_sync) still needs a one-time install-app on the live site for its
# doctypes/custom-fields/hooks to load. Idempotent: skipped when already installed.
# crm (Frappe CRM) first: ffl_core requires it from the release that brought ffl_core.crm, and
# a site made before that has none; until it is installed that code stands down
# (ffl_core.crm.installed). The migrate below then wires it to the POS (ffl_core.crm.setup).
# A failed install stops the deploy here (set -e), before migrate.
NEW_APPS="crm ffl_woo_sync"
install_new_apps() {
	local app installed
	installed="$("$UP" exec -T backend bench --site "$SITE" list-apps 2>/dev/null)" || installed=""
	for app in $NEW_APPS; do
		if ! grep -qw "$app" <<<"$installed"; then
			echo "==> installing new app on site: $app"
			"$UP" exec -T backend bench --site "$SITE" install-app "$app"
		fi
	done
}
install_new_apps

# Site config guard, re-asserted on every deploy.
# host_name is what frappe.utils.get_url() builds absolute URLs from — receipt
# PDFs (wkhtmltopdf fetches the logo by URL), email headers, print view. Unset,
# frappe falls back to http://<site>; Caddy 308s that to https, wkhtmltopdf drops
# the image, and the browser print view blocks it as mixed content. Every receipt PDF a
# production site mailed without the logo had exactly this cause. The site name
# IS the public host.
"$UP" exec -T backend bench --site "$SITE" set-config host_name "https://$SITE" >/dev/null

# Extension switches must survive a migrate (run-3 qa-r2 saw one flip it could
# not explain): snapshot before, assert (and restore + log) after.
switches="$("$UP" exec -T backend bench --site "$SITE" execute ffl_core.extensions.registry.switch_snapshot 2>/dev/null | tail -n 1 || echo '{}')"
# The new code has served the old schema since the backend swap; this is the window the plan for
# releases that change the schema (docs/zero-downtime-deploys.md) puts behind maintenance mode,
# so every deploy logs how long it is.
migrate_t0=$SECONDS
"$UP" exec -T backend bench --site "$SITE" migrate
echo "==> migrate took $((SECONDS - migrate_t0)) s"
"$UP" exec -T backend bench --site "$SITE" execute ffl_core.extensions.registry.assert_switches --args "[$(printf '%s' "$switches" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().strip() or "{}"))')]" 2>/dev/null | tail -n 1 | grep -q '"restored": \[\]' || echo "!! extension switches changed by migrate and were restored — see Error Log on $SITE"
"$UP" exec -T backend bench --site "$SITE" clear-cache
prune_dumps || echo "!! old database dumps not removed: $DUMPS in backend"
echo "==> auto-deployed $TAG to $SITE"

# Remote MCP servers ride the POS release (deploy/prod/mcp): the pinned build in
# version.env, pointed at this site. After the POS is up and migrated, because
# they verify tokens against it. A failure here must not fail the POS deploy —
# the POS is already live — but it must be loud: a ::warning:: in the Actions log.
#
# Two optional keys in deploy/prod/.env (unset = the behaviour above, unchanged):
#   MCP_ENABLED=0  skip this step entirely (no MCP servers on this host)
#   MCP_TAG=...    run this image tag instead of the one pinned in mcp/version.env
# The MCP stack is its own Compose project, named after its directory (`mcp`). A COMPOSE_PROJECT_NAME
# exported for the POS stack (a second stack on this host, see docs/self-hosting.md) must not rename it,
# so every call below runs without that variable. Production sets none, so nothing changes there.
deploy_mcp() {
	local dir="$HERE/mcp" publish base gb enabled tag mode want=2 files
	enabled="$(grep '^MCP_ENABLED=' "$ENV_FILE" | head -1 | cut -d= -f2- || true)"
	[ "$enabled" != "0" ] || { echo "==> MCP servers: skipped (MCP_ENABLED=0)"; return 0; }
	[ -f "$dir/compose.yaml" ] && [ -f "$dir/version.env" ] || return 0
	tag="$(grep '^MCP_TAG=' "$ENV_FILE" | head -1 | cut -d= -f2- || true)"
	[ -n "$tag" ] || tag="$(grep '^MCP_TAG=' "$dir/version.env" | head -1 | cut -d= -f2-)"
	publish="$(grep '^HTTP_PUBLISH_PORT=' "$ENV_FILE" | head -1 | cut -d= -f2-)"
	publish="${publish:-127.0.0.1:8080}"
	base="https://$SITE"
	# GunBroker writes on the full connector follow the store's GunBroker switch;
	# anything but a clean 1 (query failed, switch off) leaves them off.
	gb="$("$UP" exec -T backend bench --site "$SITE" execute frappe.db.get_single_value \
		--args "['GunBroker Settings', 'enabled']" 2>/dev/null | tail -n 1 | tr -d '\r ')"
	[ "$gb" = "1" ] || gb=0
	# The Range tools follow the Range extension (osa_range): on only where it is installed and
	# switched on. bench execute prints `true` for True and nothing for False or a missing app.
	range="$("$UP" exec -T backend bench --site "$SITE" execute ffl_core.extensions.is_enabled \
		--args "['osa_range']" 2>/dev/null | tail -n 1 | tr -d '\r ')"
	[ "$range" = "true" ] && range=1 || range=0
	{
		echo "# written by auto_deploy.sh on every deploy — edit version.env / the script instead"
		echo "FRAPPE_BASE_URL=$base"
		echo "FRAPPE_INTERNAL_URL=http://${publish}"
		echo "MCP_GUNBROKER_ACTIONS=$gb"
		echo "MCP_RANGE=$range"
		echo "MCP_TAG=$tag"
		# the image to run: MCP_IMAGE from deploy/prod/.env when the store builds its own
		grep -h '^MCP_IMAGE=' "$ENV_FILE" || true
	} > "$dir/.env"
	echo "==> MCP servers: $(grep '^MCP_TAG=' "$dir/.env")"
	# The website connector (mcp/compose.web.yaml) joins only on a host that holds the
	# site credentials in mcp/web.env, readable by its owner alone. Without that file every docker
	# call below is the same as before it existed.
	files=(-f "$dir/compose.yaml")
	if [ -f "$dir/web.env" ] && [ -f "$dir/compose.web.yaml" ]; then
		mode="$(stat -c %a "$dir/web.env" 2>/dev/null || stat -f %Lp "$dir/web.env")"
		if [ "${mode: -2}" = "00" ]; then
			files+=(-f "$dir/compose.web.yaml"); want=3
			echo "==> MCP servers: website connector on (mcp/web.env)"
		else
			echo "::warning title=Website connector not started on $SITE::mcp/web.env is readable by others (mode $mode). Run 'chmod 600' on it and deploy again."
		fi
	fi
	env -u COMPOSE_PROJECT_NAME docker compose "${files[@]}" --env-file "$dir/.env" pull -q &&
		env -u COMPOSE_PROJECT_NAME docker compose "${files[@]}" --env-file "$dir/.env" up -d || return 1
	for _ in $(seq 1 24); do
		[ "$(env -u COMPOSE_PROJECT_NAME docker compose "${files[@]}" --env-file "$dir/.env" ps --format '{{.Health}}' | grep -cx healthy)" -ge "$want" ] && { echo "==> MCP servers healthy"; return 0; }
		sleep 5
	done
	env -u COMPOSE_PROJECT_NAME docker compose "${files[@]}" --env-file "$dir/.env" ps || true
	return 1
}
deploy_mcp || echo "::warning title=MCP servers not healthy on $SITE::The POS deployed, but the remote MCP servers did not come up healthy — check 'docker compose -f ~/gunstore-pos/deploy/prod/mcp/compose.yaml ps' on the host."

stack_images > "$LAST_GOOD" || true

# Every release pulls a new ~4 GB image and nothing removed the old ones, so a store's disk filled
# up after a few dozen releases and the next pull failed. After a deploy that went through, remove
# the images of this host's stacks that no container uses, except the ones in KEEP_IMAGES. Other
# images on the host are not touched. An image whose tag moved to a newer pull
# is listed as <repo>:<none>, which is not a reference: it goes by its ID.
prune_images() {
	local used old
	used="$(docker ps -aq | xargs -r docker inspect --format '{{.Image}}')"
	old="$(
		stack_images | sed 's/:[^:/]*$//' | sort -u | while read -r repo; do
			docker images --no-trunc --format '{{.Repository}}:{{.Tag}} {{.ID}}' "$repo"
		done | while read -r ref id; do
			grep -qxF "$ref" <<<"$KEEP_IMAGES" || grep -qxF "$id" <<<"$used" && continue
			[ "${ref##*:}" = "<none>" ] && echo "$id" || echo "$ref"
		done
	)"
	[ -n "$old" ] || { echo "==> no old images to remove"; return 0; }
	echo "==> removing $(wc -l <<<"$old" | tr -d ' ') old image(s)"
	xargs docker rmi <<<"$old" >/dev/null
}
prune_images || echo "::warning title=Old images not removed on $SITE::The deploy went through, but removing old images failed — check 'df -h /' and 'docker images' on the host."
