#!/usr/bin/env bash
# Print the manifest digest the registry serves for an image ref, asking again for about a minute.
#
#   scripts/ci/registry_digest.sh ghcr.io/owner/image:tag   ->   sha256:<64 hex>
#
# Right after a push or a new tag, GHCR can answer "not found" for the ref it has just accepted
# (two release builds in a row failed that way although both images were in the registry). Exits 1
# only when every try failed. REGISTRY_RETRY_WAITS: the seconds to wait before each try.
set -euo pipefail
ref=${1:?usage: registry_digest.sh <image ref>}
for wait in ${REGISTRY_RETRY_WAITS:-0 3 6 12 20 30}; do
	sleep "$wait"
	if out=$(docker buildx imagetools inspect "$ref" --format '{{json .Manifest.Digest}}' 2>&1); then
		digest=$(tr -d '"' <<<"$out")
		if [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]; then
			echo "$digest"
			exit 0
		fi
	fi
	echo "registry: no digest for $ref yet: ${out}" >&2
done
echo "::error::the registry does not serve $ref" >&2
exit 1
