"""The CRM boundary: outside the CRM side, code reaches ``ffl_core.crm`` only through ``ffl_core.crm.interface``.

The CRM side (CRM_SIDE below) is the ``ffl_core.crm`` package, its endpoints (``ffl_core.api.crm``), the CRM
DocTypes, and every test and patch (a patch belongs to the release it migrates). Any other tracked ``.py`` file
under ``apps/`` fails here when it

* imports ``ffl_core.crm.<module>`` other than ``interface`` (absolute, ``from ffl_core.crm import <module>``,
  or relative from inside ffl_core), or
* names one in a dotted-path string (``frappe.enqueue("ffl_core.crm.x.f")``, ``frappe.get_attr``).

``hooks.py`` files may name CRM handlers: hooks are how the CRM side plugs in, and they move with it.
``from ffl_core.crm import installed`` (the package root) is outside code reaching in too: use the interface.

Fix a finding by importing the name from ``ffl_core.crm.interface`` (add it there if outside code really
needs it), or by a hook the CRM side subscribes to. Do not widen CRM_SIDE to let a caller through.

Run it under the bench (``make test``) or with plain Python from the repo root, no bench:
``python3 apps/ffl_core/ffl_core/tests/test_crm_boundary.py --standalone``
(the api-docs job in release-image.yml does this on every PR).
"""
from __future__ import annotations

import ast
import fnmatch
import re
import sys
import unittest
from pathlib import Path

try:
	from ffl_core.tests.test_no_store_residue import repo_root, tracked_files
except ImportError:                                   # --standalone: plain Python, no bench
	sys.path.insert(0, str(Path(__file__).resolve().parent))
	from test_no_store_residue import repo_root, tracked_files

PACKAGE = "ffl_core.crm"
INTERFACE = f"{PACKAGE}.interface"

CRM_SIDE = [
	"apps/ffl_core/ffl_core/crm/*",
	"apps/ffl_core/ffl_core/api/crm.py",
	"apps/ffl_core/ffl_core/api/crm_app.py",
	"apps/ffl_core/ffl_core/www/conversations.py",
	"apps/ffl_core/ffl_core/www/open_crm.py",
	"apps/ffl_core/ffl_core/ffl_core/doctype/crm_*/*",
	"apps/ffl_core/ffl_core/ffl_core/doctype/lead_mail_settings/*",
	"apps/ffl_core/ffl_core/ffl_core/doctype/team_mail_address/*",
	"apps/*/*/tests/*",
	"apps/*/*/patches/*",
	"apps/*/*/hooks.py",
]

DOTTED = re.compile(rf"^{re.escape(PACKAGE)}\.[A-Za-z_][\w.]*$")


def crm_side(path: str) -> bool:
	return any(fnmatch.fnmatch(path, glob) for glob in CRM_SIDE)


def _module_of(path: str) -> str:
	"""apps/ffl_core/ffl_core/api/x.py -> ffl_core.api.x (an __init__.py names its package)."""
	parts = Path(path).with_suffix("").parts[2:]
	return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _absolute(node: ast.ImportFrom, path: str) -> str:
	if not node.level:
		return node.module or ""
	package = _module_of(path).split(".")
	if not path.endswith("__init__.py"):
		package = package[:-1]
	base = package[: len(package) - node.level + 1]
	return ".".join([*base, node.module] if node.module else base)


def _past_boundary(module: str) -> bool:
	"""A module path that reaches into the CRM package other than through its interface."""
	return (module == PACKAGE or module.startswith(PACKAGE + ".")) and \
		module != INTERFACE and not module.startswith(INTERFACE + ".")


def find(path: str, source: str) -> list[str]:
	"""The boundary crossings in one outside file, as "path:line what"."""
	try:
		tree = ast.parse(source)
	except SyntaxError:
		return []
	docstrings = {id(n.body[0].value) for n in ast.walk(tree)
		if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
		and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
	found = []
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			found += [f"{path}:{node.lineno} imports {a.name}" for a in node.names if _past_boundary(a.name)]
		elif isinstance(node, ast.ImportFrom):
			module = _absolute(node, path)
			if module == PACKAGE:
				found += [f"{path}:{node.lineno} imports {PACKAGE}.{a.name}" for a in node.names if a.name != "interface"]
			elif _past_boundary(module):
				found.append(f"{path}:{node.lineno} imports {module}")
		elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings \
				and DOTTED.match(node.value) and _past_boundary(node.value):
			found.append(f"{path}:{node.lineno} names {node.value}")
	return found


def check(root: Path | None = None) -> list[str]:
	root = root or repo_root()
	files = tracked_files(root)
	if files is None:
		raise RuntimeError("git ls-files gave no answer")
	found = []
	for path in files:
		if path.startswith("apps/") and path.endswith(".py") and not crm_side(path):
			found += find(path, (root / path).read_text(encoding="utf-8", errors="replace"))
	return [f"{f} — past the CRM boundary: import it from {INTERFACE} (add the name there if outside code "
		f"needs it) or cross by a hook" for f in found]


class TestCRMBoundary(unittest.TestCase):
	def test_the_tree_keeps_the_boundary(self):
		try:
			found = check()
		except RuntimeError as exc:
			self.skipTest(str(exc))
		self.assertEqual(found, [], "\n".join(found))

	def _find(self, source: str, path: str = "apps/ffl_core/ffl_core/api/x.py") -> list[str]:
		return [f.split(" ", 1)[1] for f in find(path, source)]

	def test_an_internal_module_fails_and_the_interface_passes(self):
		self.assertEqual(self._find(
			"from ffl_core.crm.holds import KIND\n"
			"from ffl_core.crm import holds, interface\n"
			"import ffl_core.crm.web_orders\n"
			"from ffl_core.crm import installed\n"
			"from ffl_core.crm.interface import fire_changed\n"
			"from ffl_core.crm import interface as crm\n"
			"from ffl_core.crmx import y\n"),
			["imports ffl_core.crm.holds", "imports ffl_core.crm.holds", "imports ffl_core.crm.web_orders",
				"imports ffl_core.crm.installed"])

	def test_relative_imports_resolve(self):
		self.assertEqual(self._find("from ..crm import deals\nfrom ..crm.interface import x\nfrom .crm import y\n"),
			["imports ffl_core.crm.deals"])
		self.assertEqual(self._find("from .crm.holds import KIND\n", "apps/ffl_core/ffl_core/firearm.py"),
			["imports ffl_core.crm.holds"])

	def test_a_dotted_path_string_fails_but_prose_passes(self):
		self.assertEqual(self._find(
			'"""Holds live in ffl_core.crm.holds."""\n'
			'frappe.enqueue("ffl_core.crm.digest.send")\n'
			'x = "see ffl_core.crm.holds"  # prose\n'
			'frappe.get_attr("ffl_core.crm.interface.fire_changed")\n'),
			["names ffl_core.crm.digest.send"])

	def test_the_crm_side_is_exempt(self):
		for path in ("apps/ffl_core/ffl_core/crm/orders.py", "apps/ffl_core/ffl_core/api/crm.py",
				"apps/ffl_core/ffl_core/ffl_core/doctype/crm_want/crm_want.py",
				"apps/ffl_woo_sync/ffl_woo_sync/patches/web_orders_win_deals.py",
				"apps/ffl_woo_sync/ffl_woo_sync/tests/test_webhook.py", "apps/ffl_core/ffl_core/hooks.py"):
			self.assertTrue(crm_side(path), path)
		for path in ("apps/ffl_core/ffl_core/api/manual_order.py", "apps/ffl_core/ffl_core/api/crm_extra.py",
				"apps/ffl_woo_sync/ffl_woo_sync/woocommerce/webhook.py"):
			self.assertFalse(crm_side(path), path)


if __name__ == "__main__":
	if "--standalone" in sys.argv:
		try:
			found = check()
		except RuntimeError as exc:
			print(f"cannot run: {exc}", file=sys.stderr)
			sys.exit(2)
		for line in found:
			print(line)
		print(f"CRM boundary: {'FAILED, ' + str(len(found)) + ' crossing(s)' if found else 'clean'}")
		sys.exit(1 if found else 0)
	unittest.main()
