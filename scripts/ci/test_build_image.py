"""build_image.py: when the framework half is rebuilt, and what happens when the registry is no help."""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_image  # noqa: E402

REF = "ghcr.io/o/i:develop-0123456"
DOCKERFILE = build_image.DOCKERFILE.read_text()
REFS = build_image.pinned_refs(build_image.REFS.read_text())
TAG = build_image.framework_tag(DOCKERFILE, REFS)

# Logs its arguments; fails the subcommands named in $FAILS ("pull", "push", "build").
FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >> "$CALLS"
if [ "$1" = buildx ]; then echo '"sha256:'$(printf 'ab%.0s' {1..32})'"'; exit 0; fi
case " $FAILS " in *" $1 "*) echo "denied" >&2; exit 1 ;; esac
"""


class FrameworkTag(unittest.TestCase):
	def test_our_own_changes_keep_the_tag(self):
		head, mark, tail = DOCKERFILE.partition("FROM framework AS crm-ui")
		self.assertTrue(mark)
		self.assertEqual(build_image.framework_tag(head + mark + tail + "\nRUN echo more\n", REFS), TAG)
		self.assertEqual(build_image.framework_tag("# a comment\n\n" + DOCKERFILE, REFS), TAG)

	def test_a_pin_or_a_step_of_that_half_changes_it(self):
		for key in REFS:
			self.assertNotEqual(build_image.framework_tag(DOCKERFILE, {**REFS, key: "v99.0.0"}), TAG, key)
		self.assertIn("bench build --force", DOCKERFILE)
		self.assertNotEqual(build_image.framework_tag(DOCKERFILE.replace("bench build --force", "bench build", 1), REFS), TAG)

	def test_that_half_may_not_read_the_build_context(self):
		for line in ("COPY apps /x", "ADD apps /x", "COPY --chown=frappe:frappe apps /x", "RUN --mount=type=bind,target=/x true"):
			with self.assertRaises(SystemExit, msg=line):
				build_image.framework_tag(DOCKERFILE.replace("USER frappe\n", f"USER frappe\n{line}\n", 1), REFS)
		with self.assertRaises(SystemExit):
			build_image.framework_tag(DOCKERFILE.replace("AS framework\n", "AS other\n"), REFS)


class Build(unittest.TestCase):
	def run_script(self, fails: str = "", **env: str):
		with tempfile.TemporaryDirectory() as tmp:
			docker, calls = Path(tmp, "docker"), Path(tmp, "calls")
			docker.write_text(FAKE_DOCKER)
			docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
			calls.touch()
			base = {k: v for k, v in os.environ.items() if k not in ("FRAPPE_REF", "ERPNEXT_REF", "PUBLISH_FRAMEWORK")}
			done = subprocess.run([sys.executable, str(HERE / "build_image.py"), REF], capture_output=True, text=True,
				env={**base, "PATH": tmp + os.pathsep + base["PATH"], "CALLS": str(calls), "FAILS": fails,
					"REGISTRY_RETRY_WAITS": "0", **env})
			return done, [line for line in calls.read_text().splitlines() if not line.startswith("buildx ")]

	def kinds(self, calls):
		"""pull | framework (that half alone) | push | on-framework / whole (the image, with and without the context)"""
		context = f"--build-context framework=docker-image://ghcr.io/o/i:{TAG}"
		return [call.split()[0] if not call.startswith("build ") else "framework" if "--target framework" in call
			else "on-framework" if context in call else "whole" for call in calls]

	def test_a_published_framework_is_reused(self):
		for publish in ("true", "false"):
			done, calls = self.run_script(PUBLISH_FRAMEWORK=publish)
			self.assertEqual((done.returncode, self.kinds(calls)), (0, ["pull", "on-framework"]), done.stdout + done.stderr)
			self.assertIn(f"-t {REF} ", calls[-1])
			for key, value in REFS.items():
				self.assertIn(f"--build-arg {key}={value}", calls[-1])

	def test_a_missing_one_is_built_and_published_by_a_run_that_may(self):
		done, calls = self.run_script(fails="pull", PUBLISH_FRAMEWORK="true")
		self.assertEqual((done.returncode, self.kinds(calls)), (0, ["pull", "framework", "push", "on-framework"]))

	def test_a_fork_builds_everything_and_pushes_nothing(self):
		for env in ({}, {"PUBLISH_FRAMEWORK": "false"}, {"PUBLISH_FRAMEWORK": ""}):
			done, calls = self.run_script(fails="pull", **env)
			self.assertEqual((done.returncode, self.kinds(calls)), (0, ["pull", "whole"]))

	def test_a_refused_push_costs_no_failure(self):
		done, calls = self.run_script(fails="pull push", PUBLISH_FRAMEWORK="true")
		self.assertEqual((done.returncode, self.kinds(calls)), (0, ["pull", "framework", "push", "whole"]))
		self.assertIn("::warning::could not push", done.stdout)

	def test_other_refs_never_touch_the_shared_framework(self):
		done, calls = self.run_script(PUBLISH_FRAMEWORK="true", FRAPPE_REF="version-16")
		self.assertEqual((done.returncode, self.kinds(calls)), (0, ["whole"]))
		self.assertIn("--build-arg FRAPPE_REF=version-16", calls[0])
		done, calls = self.run_script(PUBLISH_FRAMEWORK="true", FRAPPE_REF="", ERPNEXT_REF=REFS["ERPNEXT_REF"])
		self.assertEqual(self.kinds(calls), ["pull", "on-framework"], "empty or equal to the pin: nothing is overridden")
		done, calls = self.run_script(FRAPPE_REF="v16;id")
		self.assertEqual((done.returncode, calls), (1, []))

	def test_a_failed_build_fails(self):
		done, _ = self.run_script(fails="build")
		self.assertEqual(done.returncode, 1)


if __name__ == "__main__":
	unittest.main()
