#!/usr/bin/env bash
# Move this bench to the framework deploy/prod/frappe-refs.env pins: frappe, erpnext, hrms and crm
# checked out at their pinned tags, reinstalled, the dev site migrated, every app's front end and ours
# (apps/ffl_core/crm_ui) built.
# Runs inside the frappe container (make dev-pin); make test refuses a bench off the pins
# (scripts/ci/run_guard.py). Usage: dev_pin.sh <site>
set -euo pipefail

site="${1:?usage: dev_pin.sh <site>}"
refs=/workspace/deploy/prod/frappe-refs.env
cd /workspace/frappe-bench

ref_of() {   # the value of KEY in frappe-refs.env
	grep -E "^$1=" "$refs" | head -n 1 | cut -d= -f2-
}

for app in frappe erpnext hrms crm; do
	key="$(echo "$app" | tr '[:lower:]' '[:upper:]')_REF"
	ref="$(ref_of "$key")"
	[ -n "$ref" ] || { echo "no $key in $refs"; exit 1; }
	remote="$(git -C "apps/$app" remote | head -n 1)"
	git -C "apps/$app" fetch -q --depth 1 "$remote" tag "$ref" || git -C "apps/$app" fetch -q --tags "$remote"
	git -C "apps/$app" checkout -q "$ref"
	# A tag that only changes the case of a file name (CRM 16.10: WhatsappTemplate… → WhatsAppTemplate…) loses the file
	# on a Mac's case-insensitive disk: git deletes the old name after writing the new one, and exits 0. Put it back.
	git -C "apps/$app" ls-files -dz | xargs -0 -r git -C "apps/$app" checkout -q --
	echo "$app: $(git -C "apps/$app" describe --tags --always)"
done

./env/bin/pip install -q -e apps/frappe -e apps/erpnext -e apps/hrms -e apps/crm
bench --site "$site" migrate
bench setup requirements --node
bench build
(cd /workspace/apps/ffl_core/crm_ui && yarn install --frozen-lockfile && yarn build)
bench version | grep -E '^(frappe|erpnext|hrms|crm) '
