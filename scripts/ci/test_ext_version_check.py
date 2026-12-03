"""Unit tests for ext_version_check.py (run by make ext-test before the extension is copied in)."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ext_version_check as evc  # noqa: E402


class Problems(unittest.TestCase):
	def test_one_step_after_the_tag_with_its_change_log_is_fine(self):
		for v in ((0, 5, 2), (0, 6, 0), (1, 0, 0), (0, 5, 1)):
			self.assertEqual(evc.problems((0, 5, 1), v, [(0, 5, 0), (0, 5, 1), v]), [], v)

	def test_a_second_bump_before_a_release_is_refused(self):
		fix = evc.problems((0, 5, 1), (0, 8, 0), [(0, 5, 1), (0, 6, 0), (0, 7, 0), (0, 8, 0)])
		self.assertEqual(len(fix), 2)
		self.assertIn("more than one step", fix[0])
		self.assertIn("0.6.0, 0.7.0, 0.8.0", fix[1])

	def test_the_change_log_names_the_version(self):
		fix = evc.problems((0, 5, 1), (0, 6, 0), [(0, 5, 2)])
		self.assertEqual(len(fix), 1)
		self.assertIn("make them the same", fix[0])


class OnARepo(unittest.TestCase):
	def repo(self, version, logs, tag):
		d = pathlib.Path(tempfile.mkdtemp())
		(d / "acme" / "change_log" / "v0").mkdir(parents=True)
		(d / "acme" / "__init__.py").write_text(f'__version__ = "{version}"\n')
		for v in logs:
			(d / "acme" / "change_log" / "v0" / f"v{v.replace('.', '_')}.md").write_text("x\n")
		git = ["git", "-C", str(d), "-c", "user.email=t@example.com", "-c", "user.name=t"]
		subprocess.run(git[:3] + ["init", "-q"], check=True)
		subprocess.run(git + ["add", "-A"], check=True)
		subprocess.run(git + ["commit", "-qm", "x"], check=True)
		if tag:
			subprocess.run(git + ["tag", tag], check=True)
		return d

	def test_no_tag_is_nothing_to_check(self):
		self.assertEqual(evc.main(self.repo("0.9.0", ["0.1.0", "0.9.0"], None), "acme"), 0)

	def test_tagged_repo(self):
		self.assertEqual(evc.main(self.repo("0.6.0", ["0.5.1", "0.6.0"], "v0.5.1"), "acme"), 0)
		self.assertEqual(evc.main(self.repo("0.7.0", ["0.5.1", "0.6.0", "0.7.0"], "v0.5.1"), "acme"), 1)


if __name__ == "__main__":
	unittest.main()
