"""Name the test modules a change can touch: what `make test-changed` runs.

    python3 scripts/ci/changed_tests.py --base origin/develop     # prints dotted names, one line

For each file that differs from the merge-base with --base (working tree included):
  * a test module: itself;
  * a Python module: every test module that names its dotted path, in an import or in a string (a
    patch target), directly or through a test helper it imports;
  * any other file (a doctype's JSON, a JS or HTML file): every test module with its file name or
    its DocType's name in a string.
GUARDS always run: they read the whole tree, so they name none of the files they protect.

lazy: direct references only. A change deep in a shared helper reaches tests that never name it,
which is why the full `make test` stays the evidence for a pull request.
"""
import argparse
import ast
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import parallel_tests  # noqa: E402
import run_guard  # noqa: E402

APPS = ("ffl_core", "ffl_integrations", "ffl_woo_sync")
GUARDS = (
	"ffl_core.tests.test_changelog",
	"ffl_core.tests.test_counter_doctype_contracts",
	"ffl_core.tests.test_crm_boundary",
	"ffl_core.tests.test_desk_page_routes",
	"ffl_core.tests.test_endpoint_gates",
	"ffl_core.tests.test_field_descriptions",
	"ffl_core.tests.test_no_retired_product_ids",
	"ffl_core.tests.test_no_store_residue",
	"ffl_core.tests.test_single_reads",
	"ffl_integrations.tests.test_distributor_layering",
	"ffl_integrations.tests.test_doctype_three_file_contract",
	"ffl_integrations.tests.test_endpoint_gates",
	"ffl_integrations.tests.test_gunbroker_field_contract",
	"ffl_integrations.tests.test_house_neutral_surfaces",
	"ffl_integrations.tests.test_no_cross_app_import",
	"ffl_integrations.tests.test_timezone_family",
	"ffl_woo_sync.tests.test_cr_doctype_contract",
	"ffl_woo_sync.tests.test_endpoint_gates",
)
DOTTED = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")


def module_name(path):
	"""apps/ffl_core/ffl_core/api/x.py -> ffl_core.api.x (a package's __init__.py -> the package)."""
	parts = path.split("/")
	if len(parts) < 4 or parts[0] != "apps" or not path.endswith(".py"):
		return None
	names = parts[2:-1] + ([] if parts[-1] == "__init__.py" else [parts[-1][:-3]])
	return ".".join(names)


def references(source):
	"""(dotted names, other strings) a Python file names: its imports and its string constants."""
	names, strings = set(), set()
	for node in ast.walk(ast.parse(source)):
		if isinstance(node, ast.Import):
			names.update(a.name for a in node.names)
		elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
			names.add(node.module)
			names.update(f"{node.module}.{a.name}" for a in node.names)
		elif isinstance(node, ast.Constant) and isinstance(node.value, str):
			(names if DOTTED.match(node.value) else strings).add(node.value)
	return names, strings


def scan(apps_dir, apps=APPS):
	"""{module: (names, strings)} for every Python file of a tests folder, helpers included, plus
	every other test module; a module's names and strings include those of the helpers it imports."""
	own = {}
	for app in apps:
		root = Path(apps_dir) / app
		for file in sorted(root.glob(f"{app}/**/*.py")):
			if file.parent.name == "tests" or file.name.startswith("test_"):
				own[".".join(file.relative_to(root).with_suffix("").parts)] = references(file.read_text())
	full = {}
	for module in own:
		seen, todo = set(), [module]
		while todo:
			current = todo.pop()
			if current in seen:
				continue
			seen.add(current)
			todo += [n for n in own[current][0] if n in own]
		full[module] = (set().union(*(own[m][0] for m in seen)), set().union(*(own[m][1] for m in seen)), seen)
	return full


def doctype_of(repo, path):
	"""The DocType a file of a doctype folder belongs to, else None."""
	folder = Path(path).parent
	if folder.parent.name != "doctype":
		return None
	try:
		return json.loads((Path(repo) / folder / f"{folder.name}.json").read_text()).get("name")
	except (OSError, ValueError):
		return None


def pick(repo, paths, tests, scanned):
	"""The sorted test modules for these changed paths, GUARDS included."""
	chosen = {g for g in GUARDS if g in tests}
	for path in paths:
		if not path.startswith("apps/"):
			continue
		module, words = module_name(path), {Path(path).name, doctype_of(repo, path)} - {None, "__init__.py"}
		for test in tests:
			names, strings, seen = scanned[test]
			if module and (module in seen or any(n == module or n.startswith(module + ".") for n in names)):
				chosen.add(test)
			elif words & strings or (not module and any(Path(path).name in s for s in strings)):
				chosen.add(test)
	return sorted(chosen)


def main():
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--base", default="origin/develop")
	parser.add_argument("--repo", default=str(HERE.parents[1]))
	args = parser.parse_args()
	try:
		paths = run_guard.changed_files(args.repo, args.base)
	except run_guard.GuardError as err:
		raise SystemExit(str(err))
	apps_dir = Path(args.repo) / "apps"
	tests = parallel_tests.discover(apps_dir, APPS)
	chosen = pick(args.repo, paths, tests, scan(apps_dir))
	print(f"{len(paths)} changed files: {len(chosen)} of {len(tests)} test modules", file=sys.stderr)
	print(" ".join(chosen))


if __name__ == "__main__":
	main()
