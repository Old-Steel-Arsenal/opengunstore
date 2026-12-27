#!/usr/bin/env python3
"""Build the production image into this machine's docker daemon.

  scripts/ci/build_image.py <registry>/<image>:<tag>

The Dockerfile's `framework` half (Frappe, ERPNext, HRMS, CRM, built) depends on the pins alone and takes most of
the build. It is kept in the registry next to the image, as framework-<hash of that half and the pins>, and is
handed to the build as a named context:
  - the tag can be pulled: only our apps are built;
  - it cannot, and PUBLISH_FRAMEWORK=true (a run of this repository, not a fork's): build it, push it, go on;
  - anything else (a fork, no login, other refs than the pinned ones): build both halves here.
A registry problem only ever costs the longer build. To build it afresh for the same pins (a security fix in a
package they do not name), delete its tag in the registry.

env: PUBLISH_FRAMEWORK; FRAPPE_REF / ERPNEXT_REF to bake in other refs than deploy/prod/frappe-refs.env (such a
build never touches the shared framework image: a branch name would pin a moving target).
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "deploy" / "prod" / "Dockerfile"
REFS = ROOT / "deploy" / "prod" / "frappe-refs.env"
GIT_REF = re.compile(r"[A-Za-z0-9._/-]+")


def pinned_refs(text: str) -> dict[str, str]:
	return dict(line.strip().split("=", 1) for line in text.splitlines() if line.strip() and not line.startswith("#"))


def stage_name(from_line: str) -> str:
	words = from_line.split()
	return words[3] if len(words) == 4 and words[2].upper() == "AS" else ""


def framework_part(dockerfile: str) -> list[str]:
	"""The instructions up to the end of the `framework` stage, comments and blank lines left out."""
	lines = [line.rstrip() for line in dockerfile.splitlines() if line.strip() and not line.lstrip().startswith("#")]
	stages = [n for n, line in enumerate(lines) if line.startswith("FROM ")]
	named = [n for n in stages if stage_name(lines[n]) == "framework"]
	if len(named) != 1:
		raise SystemExit("::error::deploy/prod/Dockerfile has no `framework` stage")
	part = lines[:next((n for n in stages if n > named[0]), len(lines))]
	for line in part:
		# What such a line copies is not in the hash: a change of ours would reuse an image without it.
		if re.match(r"(COPY|ADD)\b(?!.*--from=)", line) or re.search(r"--mount=type=bind(?!\S*from=)", line):
			raise SystemExit(f"::error::the framework half of deploy/prod/Dockerfile reads the build context: {line}")
	return part


def framework_tag(dockerfile: str, refs: dict[str, str]) -> str:
	text = "\n".join([*framework_part(dockerfile), *(f"{key}={refs[key]}" for key in sorted(refs))])
	return f"framework-{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def run(*command: str) -> bool:
	print("+", *command, flush=True)
	start = time.monotonic()
	ok = subprocess.run(command, cwd=ROOT).returncode == 0
	print(f"  {'done' if ok else 'failed'} after {time.monotonic() - start:.0f} s", flush=True)
	return ok


def build(ref: str, build_args: list[str], *extra: str) -> None:
	# `docker build`, not `buildx build`: always the daemon's own builder, so the result needs no export and load.
	if not run("docker", "build", "--provenance=false", "-f", "deploy/prod/Dockerfile", "-t", ref, *build_args, *extra, "."):
		raise SystemExit(f"::error::building {ref} failed")


def main(argv: list[str]) -> int:
	if len(argv) != 1 or ":" not in argv[0].rpartition("/")[2]:
		raise SystemExit("usage: build_image.py <registry>/<image>:<tag>")
	ref = argv[0]
	refs = pinned_refs(REFS.read_text())
	wanted = {**refs, **{key: os.environ[key] for key in ("FRAPPE_REF", "ERPNEXT_REF") if os.environ.get(key)}}
	for value in wanted.values():
		if not GIT_REF.fullmatch(value):
			raise SystemExit(f"::error::not a git ref: {value!r}")
	build_args = [arg for key, value in wanted.items() for arg in ("--build-arg", f"{key}={value}")]
	context: list[str] = []
	if wanted == refs:
		framework = f"{ref.rpartition(':')[0]}:{framework_tag(DOCKERFILE.read_text(), refs)}"
		ready = run("docker", "pull", "--quiet", framework)
		if not ready and os.environ.get("PUBLISH_FRAMEWORK") == "true":
			build(framework, build_args, "--target", "framework")
			# registry_digest.sh: the registry can say "not found" for a moment right after a push.
			ready = run("docker", "push", "--quiet", framework) and run("scripts/ci/registry_digest.sh", framework)
			if not ready:
				print(f"::warning::could not push {framework}: the next run builds it again")
		if ready:
			context = ["--build-context", f"framework=docker-image://{framework}"]
	build(ref, build_args, *context)
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
