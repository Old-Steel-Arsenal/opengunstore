"""Unit tests for ui_text.py, and the check of the tree itself (run in release-image.yml's api-docs-freshness job)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ui_text  # noqa: E402


def rules(path, source):
	return sorted({rule for _no, rule, _text in ui_text.find(path, source)})


class Rules(unittest.TestCase):
	def test_habits_are_found_in_browser_and_server_strings(self):
		for text, rule in (("Saved — open it again", "dash"), ("3 order(s)", "plural"), ("Do this BEFORE you ship", "capitals"),
				("✓ Clean", "glyph"), ("Simply press Save", "phrase")):
			with self.subTest(text):
				self.assertEqual(rules("apps/ffl_core/ffl_core/public/js/a.js", f"frappe.msgprint(__('{text}'));\n"), [rule])
				self.assertEqual(rules("apps/ffl_core/ffl_core/a.py", f'from frappe import _\nx = _("{text}")\n'), [rule])

	def test_plain_words_ranges_and_comments_pass(self):
		source = "// a note — for us\nfrappe.msgprint(__('Order saved. 10–20 days, ID and FFL checked.'));\n"
		self.assertEqual(rules("apps/ffl_core/ffl_core/public/js/a.js", source), [])

	def test_a_line_can_be_excused_with_a_reason(self):
		source = "x = __('A — B');   // ui-text: ok, the bound book's own text\n"
		self.assertEqual(rules("apps/ffl_core/ffl_core/public/js/a.js", source), [])


class Tree(unittest.TestCase):
	def test_our_screens_are_clean(self):
		self.assertEqual(ui_text.main([]), 0, "run: python3 scripts/ci/ui_text.py")


if __name__ == "__main__":
	unittest.main()
