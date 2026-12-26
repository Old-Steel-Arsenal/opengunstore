"""Verdict for the all-checks-pass job in release-image.yml.

Reads NEEDS (the workflow's toJSON(needs)), TESTS_REQUIRED, DRAFT, REUSED, PINS and
SKIP_BUILD ("true"/"false").
A draft pull request always fails: nothing ran, and a pass here would sit on
the commit as a green required check once the PR is marked ready.
A gate that failed or was cancelled fails the verdict. A skipped gate passes
only where skipping is legitimate: the test jobs on runs that do not need them
(plain develop PRs, develop pushes), and release-version (release PRs into main only). A PR that
moves the framework pins (PINS) must execute tests and upgrade, whatever its base.
api-docs-freshness and build always run, except on a push to main that REUSED the image a
release PR built and fully tested from the same tree (reuse-image): build and tests are then
skipped on purpose. A PR to develop that only touches documentation or prepares a release (SKIP_BUILD,
skip_build.py) skips build alone. reuse-image, stamp-tested and framework-change run on one kind of event each,
so their skip is never a problem; their failure is (framework-change failing means nobody knows
whether the PR moved the framework pins, so it must not pass).
"""
import json
import os
import sys

ALWAYS_RUN = {"api-docs-freshness", "build"}
OPTIONAL = {"reuse-image", "stamp-tested", "framework-change"}
REUSED_SKIP = {"build", "tests"}
PINS_RUN = {"tests", "upgrade"}


def problems(needs, tests_required, draft=False, reused=False, pins=False, skip_build=False):
	if draft:
		return ["draft pull request: the checks run once it is marked ready for review"]
	bad = []
	for job, info in sorted(needs.items()):
		result = info.get("result")
		if result in ("failure", "cancelled"):
			bad.append(f"{job}: {result}")
		elif result == "skipped" and (job in OPTIONAL or (reused and job in REUSED_SKIP)
				or (skip_build and job == "build" and not tests_required)):
			continue
		elif result == "skipped" and (job in ALWAYS_RUN or tests_required or (pins and job in PINS_RUN)):
			bad.append(f"{job}: skipped, but this run must execute it")
		elif result not in ("success", "skipped"):
			bad.append(f"{job}: unexpected result {result!r}")
	return bad


def main():
	needs = json.loads(os.environ["NEEDS"])
	bad = problems(needs, os.environ.get("TESTS_REQUIRED") == "true", os.environ.get("DRAFT") == "true",
		os.environ.get("REUSED") == "true", os.environ.get("PINS") == "true",
		os.environ.get("SKIP_BUILD") == "true")
	print("gates:", {job: info.get("result") for job, info in sorted(needs.items())})
	for line in bad:
		print(f"::error::{line}")
	return 1 if bad else 0


if __name__ == "__main__":
	sys.exit(main())
