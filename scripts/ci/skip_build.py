"""Can a pull request into develop go without the image build?

Yes when every file it touches is one of:
  - documentation: files neither the image nor its smoke test reads. Nothing under apps/ is: the image holds all of
    it (the connector serves skills from .md files, a release note is one). Nor are the tests' fixtures.
  - release preparation (version bump, release note, connector image tag): the release PR builds, smoke-tests and
    tests the same tree right after.
Reads the pages of `gh api --paginate --slurp repos/<repo>/pulls/<n>/files` on stdin and prints true or false. In a
release-preparation file every changed line must match, so code next to a version line, a file outside the lists or
a diff GitHub left out all mean "build it".
"""
import json
import re
import sys

DOCS = re.compile(r"docs/.+|[^/]+\.md|LICENSE|llms\.txt|mkdocs\.yml|deploy/prod/RUNBOOK\.md")
ANY = re.compile(r"")
SEMVER = r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?"  # bump_version.py
RULES = (
	(re.compile(r"apps/(ffl_core|ffl_integrations|ffl_woo_sync)/\1/__init__\.py"), re.compile(rf'__version__ = "{SEMVER}"')),
	(re.compile(r"apps/ffl_core/ffl_core/change_log/v\d+/v[0-9A-Za-z_-]+\.md"), ANY),
	(re.compile(r"deploy/prod/mcp/version\.env"), re.compile(r"MCP_TAG=sha-[0-9a-f]{7}")),
)
LISTED_AT_MOST = 3000  # GitHub names no more files of a pull request than this


def _docs(file):
	# A rename also takes a file away from where it was.
	return all(DOCS.fullmatch(name) for name in (file["filename"], file.get("previous_filename") or file["filename"]))


def _release_prep(file):
	line_rule = next((line for path, line in RULES if path.fullmatch(file["filename"])), None)
	if line_rule is None or file["status"] not in ("added", "modified") or not file.get("patch"):
		return False
	if line_rule is ANY:
		return True
	# split("\n"), not splitlines(): a bare \r would hide what follows it. One line out, one line in.
	changed = [line for line in file["patch"].split("\n") if line[:1] in ("+", "-")]
	return [line[0] for line in changed] == ["-", "+"] and all(line_rule.fullmatch(line[1:]) for line in changed)


def skip_build(files):
	return 0 < len(files) < LISTED_AT_MOST and all(_docs(f) or _release_prep(f) for f in files)


if __name__ == "__main__":
	print("true" if skip_build([f for page in json.load(sys.stdin) for f in page]) else "false")
