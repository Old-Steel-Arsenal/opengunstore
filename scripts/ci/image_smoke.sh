#!/usr/bin/env bash
# Smoke test of a built production image: no database, no site.
#   scripts/ci/image_smoke.sh <image>
# The checks do not depend on each other, so they run side by side; each one's output is printed whole at the end.
# The logs stay in the temporary directory it names.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
IMAGE="${1:?usage: image_smoke.sh <image>}"
LOGS="$(mktemp -d)"
echo "logs: $LOGS"

# What the compose files and the entrypoint rely on. The venv is built in frappe/build but runs in frappe/base: it must
# execute there, on an interpreter frappe's own requires-python accepts. The front ends that `bench build` does not
# check itself must be in the image.
contents() {
	local config expected
	config="$(docker image inspect --format '{{.Config.User}} {{.Config.WorkingDir}} {{json .Config.Entrypoint}} {{json .Config.Volumes}} {{index .Config.Cmd 0}}' "$IMAGE")"
	expected='frappe /home/frappe/frappe-bench ["/usr/local/bin/entrypoint.sh"] {"/home/frappe/frappe-bench/logs":{},"/home/frappe/frappe-bench/sites":{}} /home/frappe/frappe-bench/env/bin/gunicorn'
	[ "$config" = "$expected" ] || { echo "image config: $config"; echo "expected:     $expected"; return 1; }
	docker run --rm --entrypoint /home/frappe/frappe-bench/env/bin/python "$IMAGE" -c '
import os, sys
from importlib.metadata import metadata
from packaging.specifiers import SpecifierSet
import frappe, erpnext, hrms, crm, ffl_core, ffl_integrations, ffl_woo_sync
need = metadata("frappe")["Requires-Python"]
have = sys.version.split()[0]
assert SpecifierSet(need).contains(have), f"image Python {have} does not satisfy frappe {need}"
for app, path in ((crm, "www/crm.html"), (crm, "public/frontend/index.html"), (ffl_core, "public/crm_ui/.vite/manifest.json")):
	assert os.path.isfile(os.path.join(os.path.dirname(app.__file__), path)), f"front end not built: {app.__name__}/{path} missing"
apps = open("sites/apps.txt").read().split()
assert apps[0] == "frappe" and set(apps[1:4]) == {"erpnext", "hrms", "crm"} and apps[4:] == ["ffl_core", "ffl_integrations", "ffl_woo_sync"], apps
assert os.path.isfile("assets/assets.json") and not os.path.lexists("sites/assets"), "built assets belong in assets/, sites/assets is linked at start"
foreign = [p for p in (".", "apps-ext", "assets", "sites", "env", *(f"apps/{a}" for a in apps), "apps/ffl_core/ffl_core/public/crm_ui") if os.stat(p).st_uid != os.getuid()]
assert not foreign, f"not owned by frappe: {foreign}"
versions = ", ".join(f"{app.__name__} {app.__version__}" for app in (frappe, erpnext, hrms, crm, ffl_core))
print(f"image: Python {have} (frappe needs {need}), {versions}")'
}

names=()
pids=()
start() {   # start <name> <command...>
	names+=("$1")
	"${@:2}" > "$LOGS/$1" 2>&1 &
	pids+=("$!")
}
start contents contents
# baked: the scripts inside the image (this commit's), not a bind-mount of the checkout's
export EXT_TEST_BAKED=1 EXT_TEST_PLATFORM="${EXT_TEST_PLATFORM-}"
for part in build guards deps reload; do
	start "ext_replay-$part" env EXT_TEST_PART="$part" deploy/prod/tests/test_ext_replay.sh "$IMAGE"
done
start frontend_template deploy/prod/tests/test_frontend_template.sh "$IMAGE"
for name in ext_agent mcp_deploy prune_images install_new_apps roll_backend extensions_loaded auto_deploy prod_bootstrap; do
	start "$name" "deploy/prod/tests/test_$name.sh"
done

failed=()
for n in "${!pids[@]}"; do
	wait "${pids[$n]}" || failed+=("${names[$n]}")
	echo "::group::${names[$n]}"
	cat "$LOGS/${names[$n]}"
	echo "::endgroup::"
done
[ "${#failed[@]}" = 0 ] || { echo "::error::image smoke failed: ${failed[*]}"; exit 1; }
echo "image smoke: ${#names[@]} checks passed"
