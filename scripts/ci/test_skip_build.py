"""Which pull requests skip the image build (skip_build.py, all_checks_pass.py)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import all_checks_pass  # noqa: E402
from skip_build import LISTED_AT_MOST, skip_build  # noqa: E402


def changed(filename, patch, status="modified"):
	return {"filename": filename, "status": status, "patch": patch}


INIT = "apps/ffl_core/ffl_core/__init__.py"
BUMP = changed(INIT, '@@ -1,4 +1,4 @@\n-__version__ = "2.4.4"\n+__version__ = "2.4.5"\n \n # context')
NOTE = changed("apps/ffl_core/ffl_core/change_log/v2/v2_4_5.md", "@@ -0,0 +1 @@\n+### Version 2.4.5", "added")
MCP = changed("deploy/prod/mcp/version.env", "@@ -4 +4 @@\n-MCP_TAG=sha-9676877\n+MCP_TAG=sha-d29eb3a")
API = changed("docs/api/openapi.json", '@@ -5 +5 @@\n-    "version": "2.4.4",\n+    "version": "2.4.5",')
GUIDE = changed("docs/guide/sell.md", "@@ -1 +1 @@\n-x\n+y")
SCREENSHOT = {"filename": "docs/guide/img/sell.webp", "status": "added"}  # binary: GitHub sends no patch


class TestSkipBuild(unittest.TestCase):
	def test_a_release_prep_skips(self):
		self.assertTrue(skip_build([BUMP, NOTE, MCP, API]))

	def test_documentation_skips_alone_or_with_a_release_prep(self):
		docs = [GUIDE, SCREENSHOT, dict(GUIDE, status="removed"), *(changed(name, "@@ -1 +1 @@\n-x\n+y") for name in
			("README.md", "CONTRIBUTING.md", "SECURITY.md", "LICENSE", "llms.txt", "mkdocs.yml", "deploy/prod/RUNBOOK.md"))]
		for file in docs:
			self.assertTrue(skip_build([file]), file)
		self.assertTrue(skip_build([*docs, BUMP, NOTE]))
		self.assertTrue(skip_build([{"filename": "docs/b.md", "previous_filename": "docs/a.md", "status": "renamed"}]))

	def test_text_the_image_or_its_smoke_reads_builds(self):
		for name in ("apps/ffl_core/README.md", "apps/ffl_core/connector_skills/receive-goods/SKILL.md",
				"deploy/prod/tests/ext_hello/README.md", "deploy/prod/gunicorn.conf.py", "scripts/README.md",
				"apps/docs/x.md", "docs", "requirements.txt", ".github/workflows/ci.yml", "README.md\n"):
			self.assertFalse(skip_build([GUIDE, changed(name, "@@ -1 +1 @@\n-x\n+y")]), name)
		self.assertFalse(skip_build([{"filename": "docs/a.md", "previous_filename": "apps/ffl_core/a.md", "status": "renamed"}]))

	def test_a_file_list_github_may_have_cut_short_builds(self):
		self.assertTrue(skip_build([GUIDE] * (LISTED_AT_MOST - 1)))
		self.assertFalse(skip_build([GUIDE] * LISTED_AT_MOST))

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
			self.assertFalse(skip_build([BUMP, other]), other)
		self.assertFalse(skip_build([]))

	def test_only_such_a_develop_pr_may_skip_the_build(self):
		needs = {job: {"result": "success"} for job in ("api-docs-freshness", "framework-change")}
		needs["build"] = {"result": "skipped"}
		self.assertEqual(all_checks_pass.problems(needs, False, skip_build=True), [])
		self.assertEqual(len(all_checks_pass.problems(needs, False)), 1)
		self.assertEqual(len(all_checks_pass.problems(needs, True, skip_build=True)), 1)
		needs["api-docs-freshness"] = {"result": "skipped"}
		self.assertEqual(len(all_checks_pass.problems(needs, False, skip_build=True)), 1)


if __name__ == "__main__":
	unittest.main()
