"""Tests for scripts/ci/changed_tests.py: the pick on a small tree, and that GUARDS name real modules.

python3 -m unittest discover -s scripts/ci -p 'test_*.py'
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import changed_tests as ct  # noqa: E402

TREE = {
	"api/orders.py": "",
	"api/orders_extra.py": "",
	"api/idle.py": "",
	"public/js/register.js": "",
	"doctype/cash_close/cash_close.json": '{"name": "Cash Close"}',
	"doctype/cash_close/cash_close.py": "",
	"tests/helpers.py": "from demo.api.orders import create\n",
	"tests/test_direct.py": "from demo.api import orders\ndef test_a(): pass\n",
	"tests/test_patched.py": "def test_a(): patch('demo.api.orders.create')\n",
	"tests/test_through_helper.py": "from demo.tests.helpers import create\ndef test_a(): pass\n",
	"tests/test_doctype.py": "def test_a(): new_doc('Cash Close')\n",
	"tests/test_js.py": "def test_a(): read('public/js/register.js')\n",
	"tests/test_other.py": "def test_a(): pass\n",
}


class Pick(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.repo = Path(tmp.name)
		for rel, body in TREE.items():
			path = self.repo / "apps" / "demo" / "demo" / rel
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text(body)

	def pick(self, *paths):
		apps = self.repo / "apps"
		tests = ct.parallel_tests.discover(apps, ["demo"])
		chosen = ct.pick(self.repo, [f"apps/demo/demo/{p}" for p in paths], tests, ct.scan(apps, ["demo"]))
		return [m.rsplit(".", 1)[1] for m in chosen]

	def test_a_module_picks_its_importers_patchers_and_helper_users(self):
		self.assertEqual(self.pick("api/orders.py"), ["test_direct", "test_patched", "test_through_helper"])

	def test_a_name_that_only_starts_the_same_is_not_a_reference(self):
		self.assertEqual(self.pick("api/orders_extra.py"), [])

	def test_a_helper_picks_its_users_and_a_test_picks_itself(self):
		self.assertEqual(self.pick("tests/helpers.py", "tests/test_other.py"), ["test_other", "test_through_helper"])

	def test_a_doctype_is_found_by_its_name_from_either_file(self):
		self.assertEqual(self.pick("doctype/cash_close/cash_close.json"), ["test_doctype"])
		self.assertEqual(self.pick("doctype/cash_close/cash_close.py"), ["test_doctype"])

	def test_a_front_end_file_is_found_by_its_file_name(self):
		self.assertEqual(self.pick("public/js/register.js"), ["test_js"])

	def test_a_file_no_test_names_picks_nothing(self):
		self.assertEqual(self.pick("api/idle.py"), [])


class Guards(unittest.TestCase):
	def test_every_guard_is_a_test_module_and_is_always_picked(self):
		repo = Path(__file__).resolve().parents[2]
		tests = ct.parallel_tests.discover(repo / "apps", ct.APPS)
		self.assertEqual([g for g in ct.GUARDS if g not in tests], [])
		self.assertEqual(ct.pick(repo, ["docs/testing.md"], tests, {}), sorted(ct.GUARDS))


if __name__ == "__main__":
	unittest.main()
