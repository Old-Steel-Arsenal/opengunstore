"""Fill the old site of an upgrade run with the documents the old release's tests write.

    python3 upgrade_seed.py --bench frappe-bench --site ci.localhost

Most tests roll everything back. The modules of upgrade_seed_modules.txt run here, on the old release's
code: they commit, so they leave their documents, and the test classes of KEEP are made to. Their failures
are warnings: they are here for their data. A document type of MUST_HAVE without a row afterwards is an
error: the migrate would meet an empty table and prove nothing.
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import parallel_tests as pt  # noqa: E402

LIST = HERE / "upgrade_seed_modules.txt"
MUST_HAVE = ("Sales Order", "Sales Invoice", "Delivery Note", "Payment Entry", "GL Entry", "Stock Entry", "Stock Ledger Entry",
	"Serial No", "Serial and Batch Bundle", "POS Closing Entry", "Cash Drawer Close", "Form 4473 Log", "FFL Disposition")
# Test classes whose writes are kept. Small ones with random names only: the new release's whole suite, the class
# itself included, runs on this site next, and can trip over every document left there.
KEEP = ("ffl_woo_sync.tests.test_storage_web.RevenueDeliveryTakesFromLocation",)


def listed(text):
	return [line.split("#")[0].strip() for line in text.splitlines() if line.split("#")[0].strip()]


def in_release(modules, apps_dir):
	"""The listed modules the old release has: a test written since is not in it."""
	return [m for m in modules if (Path(apps_dir) / m.split(".")[0] / Path(*m.split("."))).with_suffix(".py").is_file()]


def rows(args, database):
	"""{table: rows} of the site's database, exact."""
	def query(sql):
		return subprocess.run(pt.db_command(args, "mariadb", "-N", "-B", database, "-e", sql), check=True, capture_output=True,
			text=True, env=pt.db_env(args)).stdout.splitlines()

	tables = query("select table_name from information_schema.tables where table_schema = database() and table_type = 'BASE TABLE'")
	counted = query(" union all ".join(f"select '{t}', count(*) from `{t}`" for t in tables))
	return {t: int(n) for t, n in (line.split("\t") for line in counted)}


def missing(before, after, must_have):
	return [d for d in must_have if after.get(f"tab{d}", 0) <= before.get(f"tab{d}", 0)]


def main():
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--bench", type=Path, required=True)
	parser.add_argument("--site", default="ci.localhost")
	parser.add_argument("--db-root-password", default="root")
	args = parser.parse_args()
	bench = args.bench.resolve()
	common = pt.read_json(bench / "sites" / "common_site_config.json", {})
	args.db_host, args.db_port = common.get("db_host", "127.0.0.1"), common.get("db_port", 3306)
	database = pt.read_json(bench / "sites" / args.site / "site_config.json", {})["db_name"]

	modules = in_release(listed(LIST.read_text()), bench / "apps")
	before, result = rows(args, database), bench / "logs" / "upgrade-seed.json"
	result.unlink(missing_ok=True)
	subprocess.run([str(bench / "env" / "bin" / "python"), str(HERE / "parallel_worker.py"), "--site", args.site,
		"--modules", ",".join(modules), "--result", str(result), "--keep", ",".join(KEEP)], cwd=bench / "sites", check=False)
	done = pt.read_json(result, {"crash": "the worker left no result"})
	after = rows(args, database)

	if done.get("crash"):
		print(f"::error::the seeding worker crashed: {done['crash']}")
	for module in done.get("failed_modules", []):
		print(f"::warning::the old release's {module} failed; it only seeds data here")
	added = {t: after[t] - before.get(t, 0) for t in after if after[t] > before.get(t, 0)}
	print(f"seeded with {len(modules)} modules, {done.get('tests_run', 0)} tests: {sum(added.values())} rows in {len(added)} tables")
	print("  " + ", ".join(f"{t[3:]} {n}" for t, n in sorted(added.items(), key=lambda kv: (-kv[1], kv[0]))))
	empty = missing(before, after, MUST_HAVE)
	if empty:
		print(f"::error::the seeding left no {', '.join(empty)}: a module of {LIST.name} no longer commits it; add a test class that writes it to KEEP")
	return 1 if empty or done.get("crash") else 0


if __name__ == "__main__":
	sys.exit(main())
