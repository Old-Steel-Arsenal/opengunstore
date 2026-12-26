"""Keep the framework half of the CI site (frappe, ERPNext, HRMS, the setup wizard) between runs.

    python3 site_template.py save --bench frappe-bench --site ci.localhost --dir site-template
    python3 site_template.py load --bench frappe-bench --site ci.localhost --dir site-template

`save` dumps the site's database and its site_config.json into --dir; `load` recreates the site from
them. The caller keys --dir on what fills the site: the framework refs and ffl_core's setup code. Our
own apps are never in it: they change with every commit and are installed after `load`.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import parallel_tests as pt  # noqa: E402

DUMP, CONFIG = "database.sql", "site_config.json"


def save(args, sites):
	conf = pt.read_json(sites / args.site / CONFIG, None)
	if not conf:
		raise SystemExit(f"{args.site} has no site_config.json")
	args.dir.mkdir(parents=True, exist_ok=True)
	pt.dump_database(args, conf["db_name"], args.dir / DUMP)
	# The database server moves between runs: its address belongs to common_site_config.json.
	conf = {k: v for k, v in conf.items() if k not in ("db_host", "db_port", "db_socket")}
	(args.dir / CONFIG).write_text(json.dumps(conf, indent=1))   # last: load looks for it


def load(args, sites):
	conf = pt.read_json(args.dir / CONFIG, None)
	if not conf:
		raise SystemExit(f"no site template in {args.dir}")
	pt.load_database(args, args.dir / DUMP, conf["db_name"], conf["db_password"])
	pt.write_site(sites, args.site, conf)


def main():
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("action", choices=("save", "load"))
	parser.add_argument("--bench", type=Path, required=True)
	parser.add_argument("--site", default="ci.localhost")
	parser.add_argument("--dir", type=Path, required=True)
	parser.add_argument("--db-root-password", default="root")
	args = parser.parse_args()
	sites = args.bench / "sites"
	common = pt.read_json(sites / "common_site_config.json", {})
	args.db_host, args.db_port = common.get("db_host", "127.0.0.1"), common.get("db_port", 3306)
	(save if args.action == "save" else load)(args, sites)


if __name__ == "__main__":
	main()
