"""Does a pull request only prepare a release (version bump, release note, connector image tag)?

Reads the pages of `gh api --paginate --slurp repos/<repo>/pulls/<n>/files` on stdin and prints
true or false. release-image.yml skips the image build of such a PR into develop: the release PR
builds, smoke-tests and tests the same tree right after. Every changed line must match, so code
next to a version line, a file outside the list or a diff GitHub left out all mean "build it".
"""
import json
import re
import sys

ANY = re.compile(r"")
SEMVER = r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?"  # bump_version.py
RULES = (
	(re.compile(r"apps/(ffl_core|ffl_integrations|ffl_woo_sync)/\1/__init__\.py"), re.compile(rf'__version__ = "{SEMVER}"')),
	(re.compile(r"apps/ffl_core/ffl_core/change_log/v\d+/v[0-9A-Za-z_-]+\.md"), ANY),
	(re.compile(r"deploy/prod/mcp/version\.env"), re.compile(r"MCP_TAG=sha-[0-9a-f]{7}")),
	(re.compile(r"docs/api/openapi\.json"), re.compile(rf' *"version": "{SEMVER}",')),
)


def _allowed(file):
	line_rule = next((line for path, line in RULES if path.fullmatch(file["filename"])), None)
	if line_rule is None or file["status"] not in ("added", "modified") or not file.get("patch"):
		return False
	if line_rule is ANY:
		return True
	# split("\n"), not splitlines(): a bare \r would hide what follows it. One line out, one line in.
	changed = [line for line in file["patch"].split("\n") if line[:1] in ("+", "-")]
	return [line[0] for line in changed] == ["-", "+"] and all(line_rule.fullmatch(line[1:]) for line in changed)


def version_only(files):
	return bool(files) and all(_allowed(f) for f in files)


if __name__ == "__main__":
	print("true" if version_only([f for page in json.load(sys.stdin) for f in page]) else "false")
