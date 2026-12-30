"""Declare the ``catalog`` queue in common_site_config ``workers``.

The local catalog (an extension) syncs on a worker of its own, so an hour-long feed never
sits in front of other jobs. An extension may not write the server's configuration, so the
queue is declared here: by the queue-catalog container before it starts ``bench worker``
(no Frappe context needed), and by the extension's setup through :func:`ensure`.

    env/bin/python -m ffl_integrations.distributor.catalog_queue sites/common_site_config.json

Frappe only accepts a queue listed there (background_jobs.get_queues_timeout), and
``bench worker --queue catalog`` refuses to start otherwise. Merged: other queues, other
keys and an operator's own catalog timeout stay.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

QUEUE = "catalog"
TIMEOUT_SECONDS = 1500


def merged(config: dict) -> tuple[dict, bool]:
	"""PURE: ``(config with the catalog queue declared, changed?)``."""
	workers = config.get("workers")
	if isinstance(workers, dict) and QUEUE in workers:
		return config, False
	out = dict(config)
	out["workers"] = dict(workers if isinstance(workers, dict) else {})
	out["workers"][QUEUE] = {"timeout": TIMEOUT_SECONDS}
	return out, True


def declare(path: str) -> bool:
	"""Write the merged config atomically (temp file + rename). True if changed."""
	config, mode = {}, 0o644
	if os.path.exists(path):
		with open(path) as fh:
			config = json.load(fh)
		mode = os.stat(path).st_mode & 0o777
	config, changed = merged(config)
	if changed:
		fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".tmp")
		with os.fdopen(fd, "w") as fh:
			json.dump(config, fh, indent=1, sort_keys=True)
		os.chmod(tmp, mode)
		os.replace(tmp, path)
	return changed


def ensure() -> None:
	"""Declare the queue on this bench, through Frappe's own config writer."""
	import frappe
	from frappe.installer import update_site_config

	path = os.path.join(frappe.local.sites_path, "common_site_config.json")
	if not os.path.exists(path):
		return
	config, changed = merged(frappe.get_file_json(path))
	if changed:
		update_site_config("workers", config["workers"], site_config_path=path)


if __name__ == "__main__":
	declare(sys.argv[1] if len(sys.argv) > 1 else "sites/common_site_config.json")
