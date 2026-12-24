"""Which pull requests skip the image build (version_only.py, all_checks_pass.py)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import all_checks_pass  # noqa: E402
from version_only import version_only  # noqa: E402


def changed(filename, patch, status="modified"):
	return {"filename": filename, "status": status, "patch": patch}


INIT = "apps/ffl_core/ffl_core/__init__.py"
BUMP = changed(INIT, '@@ -1,4 +1,4 @@\n-__version__ = "2.4.4"\n+__version__ = "2.4.5"\n \n # context')
NOTE = changed("apps/ffl_core/ffl_core/change_log/v2/v2_4_5.md", "@@ -0,0 +1 @@\n+### Version 2.4.5", "added")
MCP = changed("deploy/prod/mcp/version.env", "@@ -4 +4 @@\n-MCP_TAG=sha-9676877\n+MCP_TAG=sha-d29eb3a")
API = changed("docs/api/openapi.json", '@@ -5 +5 @@\n-    "version": "2.4.4",\n+    "version": "2.4.5",')


class TestVersionOnly(unittest.TestCase):
	def test_a_release_prep_is_version_only(self):
		self.assertTrue(version_only([BUMP, NOTE, MCP, API]))

	def test_anything_else_builds(self):
		for other in (
			changed("apps/ffl_core/ffl_core/hooks.py", '@@ -1 +1 @@\n-__version__ = "1"\n+__version__ = "2"'),
			changed(INIT, '@@ -1 +1,2 @@\n-__version__ = "2.4.4"\n+__version__ = "2.4.5"\n+import os'),
			changed(INIT, '@@ -1 +1 @@\n-__version__ = "2.4.4"\n+__version__ = "2.4.5"; import os'),
			changed(INIT, '@@ -1 +1 @@\n-__version__ = "2.4.4"\n+__version__ = "2.4.5"\rimport os'),
			changed(INIT, '@@ -1 +1 @@\n-__version__ = "2.4.4"\n+__version__ = "oops"'),
			changed(INIT, '@@ -1 +0,0 @@\n-__version__ = "2.4.4"'),
			changed("deploy/prod/mcp/version.env", "@@ -4 +4,2 @@\n-MCP_TAG=sha-9676877\n+MCP_TAG=sha-d29eb3a\n+OTHER=1"),
			changed(NOTE["filename"], "@@ -1 +0,0 @@\n-x", "removed"),
			{"filename": INIT, "status": "modified"},
		):
			self.assertFalse(version_only([BUMP, other]), other)
		self.assertFalse(version_only([]))

	def test_only_a_version_only_develop_pr_may_skip_the_build(self):
		needs = {job: {"result": "success"} for job in ("api-docs-freshness", "framework-change")}
		needs["build"] = {"result": "skipped"}
		self.assertEqual(all_checks_pass.problems(needs, False, version_only=True), [])
		self.assertEqual(len(all_checks_pass.problems(needs, False)), 1)
		self.assertEqual(len(all_checks_pass.problems(needs, True, version_only=True)), 1)
		needs["api-docs-freshness"] = {"result": "skipped"}
		self.assertEqual(len(all_checks_pass.problems(needs, False, version_only=True)), 1)


if __name__ == "__main__":
	unittest.main()
