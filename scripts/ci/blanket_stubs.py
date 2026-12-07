"""Find tests that stub a Frappe read primitive wholesale (docs/testing.md rule 4).

Frappe calls `get_doc`, `db.get_value`, `db.sql`, `get_all`, `get_hooks`, ... itself, under the code a
test runs. When an earlier test on the same worker cleared the caches, building a Meta or reading
System Settings goes through whatever the test patched, and a blanket answer becomes that Meta or
that document: `'Meta' object has no attribute 'istable'`, StopIteration, the wrong time zone. The
module passes alone and fails after some neighbours, which the CI gate reports as FLAKY.

The fix is `ffl_core.tests.narrow_stubs.answer_only`: it answers only the doctype / query under test
and hands every other call to the real function. This check fails when a test file patches one of
these primitives any other way, beyond the count `blanket_stubs_allowlist.txt` records for it. Those
entries passed a run with the caches cleared before every test; the list only shrinks.

    python3 scripts/ci/blanket_stubs.py            # check the tree (also run by test_blanket_stubs.py)
    python3 scripts/ci/blanket_stubs.py --rewrite  # after a fix: lower the counts to the tree (never raises one)
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).resolve().parent / "blanket_stubs_allowlist.txt"
APPS = ("ffl_core", "ffl_integrations", "ffl_woo_sync")
EXEMPT = {"apps/ffl_core/ffl_core/tests/narrow_stubs.py"}  # the narrow patcher itself

PRIMITIVES = (
	"get_doc", "get_cached_doc", "get_last_doc", "get_cached_value", "get_value", "get_values",
	"get_single_value", "get_all", "get_list", "sql", "exists", "count", "get_hooks", "get_meta",
)
# "frappe.db.get_value", "ffl_x.mod.frappe.get_doc" (the same frappe module), "frappe.db" itself
TARGET = re.compile(r"(?:^|\.)frappe(?:\.db(?:\.(?:%s))?|\.(?:%s))$" % ("|".join(PRIMITIVES), "|".join(PRIMITIVES)))
HOW_TO_FIX = (
	"Frappe calls these primitives itself (Meta builds, System Settings, hooks) whenever an earlier test "
	"cleared the caches, so a blanket stub answers Frappe too and the test passes or fails depending on "
	"which module ran before it. Answer only the doctype / query under test and pass the rest through: "
	"`with answer_only(\"frappe.db.get_value\", doctype_is(\"Serial No\"), return_value=...) as gv:` "
	"(ffl_core/tests/narrow_stubs.py, docs/testing.md rule 4)."
)


def _is_patch(func: ast.expr) -> bool:
	"""patch, mock.patch, patch.object, and a test's own wrappers (self._patch, _patch_object, ...)."""
	name = ast.unparse(func)
	return name.endswith("patch.object") or "patch" in name.rsplit(".", 1)[-1]


def find(source: str) -> list[tuple[int, str]]:
	"""(line, target) of every blanket stub of a Frappe primitive in one file's source."""
	hits = []
	for node in ast.walk(ast.parse(source)):
		target = None
		if isinstance(node, ast.Call) and node.args:
			first = node.args[0]
			if not _is_patch(node.func):
				pass
			elif isinstance(first, ast.Constant) and isinstance(first.value, str):  # patch("frappe.db.sql")
				target = first.value
			elif len(node.args) > 1 and isinstance(node.args[1], ast.Constant) \
					and isinstance(node.args[1].value, str):  # patch.object(frappe.db, "sql")
				target = f"{ast.unparse(first)}.{node.args[1].value}"
		elif isinstance(node, ast.Assign):  # frappe.get_all = fake
			for each in node.targets:
				if isinstance(each, ast.Attribute):
					target = ast.unparse(each)
		if target and TARGET.search(target):
			hits.append((node.lineno, target))
	return sorted(hits)


def scan(repo: Path = REPO) -> dict[str, list[tuple[int, str]]]:
	"""{repo-relative path: hits} over the test code of our apps."""
	found = {}
	for app in APPS:
		for path in sorted((repo / "apps" / app / app).rglob("*.py")):
			rel = path.relative_to(repo).as_posix()
			if rel in EXEMPT or not ("/tests/" in rel or path.name.startswith("test_")):
				continue
			hits = find(path.read_text(encoding="utf-8"))
			if hits:
				found[rel] = hits
	return found


def read_allowlist(text: str) -> dict[str, int]:
	allowed = {}
	for line in text.splitlines():
		line = line.split("#", 1)[0].strip()
		if line:
			path, count = line.split()
			allowed[path] = int(count)
	return allowed


def problems(found: dict[str, list[tuple[int, str]]], allowed: dict[str, int]) -> list[str]:
	out = []
	for rel, hits in sorted(found.items()):
		limit = allowed.get(rel, 0)
		if len(hits) > limit:
			lines = ", ".join(f"line {line}: {target}" for line, target in hits)
			was = f"; the allowlist keeps {limit} existing ones" if limit else ""
			out.append(f"{rel} stubs a Frappe primitive wholesale {len(hits)} time(s){was} ({lines}). {HOW_TO_FIX}")
	for rel, limit in sorted(allowed.items()):
		have = len(found.get(rel, ()))
		if have < limit:
			out.append(f"{rel} is down to {have} blanket stub(s) from {limit}: good. Run "
				"`python3 scripts/ci/blanket_stubs.py --rewrite` (it only lowers counts) so they cannot grow back.")
	return out


HEADER = """\
# Test files that still stub a Frappe read primitive wholesale, with how many such stubs each has.
# Read by scripts/ci/blanket_stubs.py (run by test_blanket_stubs.py in CI). Every file here passed
# a run with frappe.clear_cache() before each test, so these stubs do not fail today; new ones go
# through ffl_core.tests.narrow_stubs.answer_only instead (docs/testing.md rule 4). This list only
# shrinks: fix a file, then lower its count (or `python3 scripts/ci/blanket_stubs.py --rewrite`).
#
# <path>  <count>
"""


def main(argv: list[str]) -> int:
	found = scan()
	allowed = read_allowlist(ALLOWLIST.read_text(encoding="utf-8")) if ALLOWLIST.exists() else {}
	if argv == ["--rewrite"]:  # only ever lowers a count: a new blanket stub is never allowlisted this way
		kept = {rel: min(limit, len(found.get(rel, ()))) for rel, limit in allowed.items()}
		ALLOWLIST.write_text(HEADER + "".join(f"{rel}  {n}\n" for rel, n in sorted(kept.items()) if n))
		print(f"{ALLOWLIST.name}: {sum(1 for n in kept.values() if n)} file(s)")
		return 0
	issues = problems(found, allowed)
	for issue in issues:
		print(f"::error::{issue}")
	return 1 if issues else 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
