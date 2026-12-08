"""No new blanket stub of a Frappe read primitive in a test (scripts/ci/blanket_stubs.py).

python3 -m unittest discover -s scripts/ci -p 'test_*.py'
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import blanket_stubs  # noqa: E402


class NoNewBlanketStubs(unittest.TestCase):
	maxDiff = None

	def test_the_tree_adds_no_blanket_stub_beyond_the_allowlist(self):
		allowed = blanket_stubs.read_allowlist(blanket_stubs.ALLOWLIST.read_text(encoding="utf-8"))
		self.assertEqual(blanket_stubs.problems(blanket_stubs.scan(), allowed), [])


class Finds(unittest.TestCase):
	def test_every_spelling_of_a_frappe_primitive_patch(self):
		source = (
			"import frappe\n"
			"from unittest import mock\n"
			"from unittest.mock import patch\n"
			"@patch('frappe.get_all', return_value=[])\n"  # 4
			"def t():\n"
			"\twith patch('frappe.db.get_value') as gv, \\\n"  # 6
			"\t\tmock.patch('ffl_x.mod.frappe.db.sql', side_effect=[1, 2]), \\\n"  # 7
			"\t\tpatch.object(frappe.db, 'get_single_value', return_value='x'), \\\n"  # 8
			"\t\tpatch.object(frappe, 'get_hooks', return_value=[]), \\\n"  # 9
			"\t\tpatch('ffl_x.client.frappe.db', new_callable=object):\n"  # 10
			"\t\tpass\n"
			"\tfrappe.get_doc = lambda *a: None\n"  # 12
		)
		self.assertEqual([line for line, _ in blanket_stubs.find(source)], [4, 6, 7, 8, 9, 10, 12])

	def test_a_tests_own_patch_helpers(self):
		source = (
			"import frappe\n"
			"class T:\n"
			"\tdef setUp(self):\n"
			"\t\tself._patch('frappe.db.get_value', return_value=None)\n"  # 4
			"\t\tself._patch_object(frappe, 'get_doc', return_value=None)\n"  # 5
			"\t\tself._patch('frappe.enqueue')\n"
			"\t\tself._patch_object(frappe.db, 'set_value')\n"
		)
		self.assertEqual([line for line, _ in blanket_stubs.find(source)], [4, 5])

	def test_leaves_narrow_stubs_writes_and_module_local_names_alone(self):
		source = (
			"import frappe\n"
			"from unittest.mock import patch\n"
			"from ffl_core.tests.narrow_stubs import answer_only, doctype_is\n"
			"def t():\n"
			"\twith answer_only('frappe.db.get_value', doctype_is('Item'), return_value=1), \\\n"
			"\t\tpatch('frappe.db.set_value'), patch('frappe.enqueue'), \\\n"
			"\t\tpatch('ffl_x.mod.get_value'), patch('ffl_x.mod.frappe'), \\\n"  # the module's name only
			"\t\tpatch.object(frappe.db, 'commit'):\n"
			"\t\tpass\n"
		)
		self.assertEqual(blanket_stubs.find(source), [])


class Verdict(unittest.TestCase):
	HITS = {"apps/a/a/tests/test_x.py": [(3, "frappe.get_all"), (9, "frappe.db.sql")]}

	def test_a_file_not_listed_fails_and_says_how_to_fix(self):
		[issue] = blanket_stubs.problems(self.HITS, {})
		self.assertIn("apps/a/a/tests/test_x.py", issue)
		self.assertIn("line 9: frappe.db.sql", issue)
		self.assertIn("answer_only", issue)

	def test_a_listed_file_may_keep_its_count_but_not_grow(self):
		self.assertEqual(blanket_stubs.problems(self.HITS, {"apps/a/a/tests/test_x.py": 2}), [])
		[issue] = blanket_stubs.problems(self.HITS, {"apps/a/a/tests/test_x.py": 1})
		self.assertIn("the allowlist keeps 1", issue)

	def test_a_fixed_file_must_shrink_the_allowlist(self):
		issues = blanket_stubs.problems(self.HITS, {"apps/a/a/tests/test_x.py": 3, "apps/a/a/tests/test_gone.py": 1})
		self.assertEqual(len(issues), 2)
		self.assertTrue(all("--rewrite" in i for i in issues))

	def test_allowlist_comments_and_blank_lines(self):
		self.assertEqual(blanket_stubs.read_allowlist("# head\n\napps/a.py  2  # note\n"), {"apps/a.py": 2})


if __name__ == "__main__":
	unittest.main()
