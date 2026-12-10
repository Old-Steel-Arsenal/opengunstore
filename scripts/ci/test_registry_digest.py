"""registry_digest.sh against a fake docker that fails a set number of times first."""
import os
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "registry_digest.sh")
DIGEST = "sha256:" + "ab" * 32

FAKE_DOCKER = """#!/usr/bin/env bash
n=$(cat "$COUNT_FILE" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$COUNT_FILE"
if [ "$n" -le "$FAILS" ]; then echo "ERROR: $4: not found" >&2; exit 1; fi
echo "\\"$ANSWER\\""
"""


class RegistryDigest(unittest.TestCase):
	def run_script(self, fails: int, answer: str = DIGEST, tries: int = 3):
		with tempfile.TemporaryDirectory() as tmp:
			docker = os.path.join(tmp, "docker")
			with open(docker, "w") as f:
				f.write(FAKE_DOCKER)
			os.chmod(docker, os.stat(docker).st_mode | stat.S_IEXEC)
			count = os.path.join(tmp, "count")
			env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], COUNT_FILE=count,
				FAILS=str(fails), ANSWER=answer, REGISTRY_RETRY_WAITS=" ".join(["0"] * tries))
			done = subprocess.run(["bash", SCRIPT, "ghcr.io/o/i:t"], env=env, capture_output=True, text=True)
			with open(count) as f:
				return done, int(f.read())

	def test_a_digest_on_the_first_try(self):
		done, calls = self.run_script(fails=0)
		self.assertEqual((done.returncode, done.stdout.strip(), calls), (0, DIGEST, 1))

	def test_not_found_right_after_a_push_is_asked_again(self):
		done, calls = self.run_script(fails=2)
		self.assertEqual((done.returncode, done.stdout.strip(), calls), (0, DIGEST, 3))
		self.assertIn("not found", done.stderr)

	def test_fails_once_every_try_failed(self):
		done, calls = self.run_script(fails=5)
		self.assertEqual((done.returncode, done.stdout, calls), (1, "", 3))
		self.assertIn("::error::the registry does not serve ghcr.io/o/i:t", done.stderr)

	def test_an_answer_that_is_no_digest_counts_as_a_failure(self):
		done, _ = self.run_script(fails=0, answer="null")
		self.assertEqual(done.returncode, 1)


if __name__ == "__main__":
	unittest.main()
