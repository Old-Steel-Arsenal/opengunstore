"""An extension keeps one version until it is released (run by `make ext-test`, on the host).

A release is a tag v<version> in the extension's repo. Between two releases the version
moves once, one step from the last tag (next patch, minor or major), and the change log has
one new file, for that version. Bumping again for each merged PR leaves versions that were
never published and change logs nobody saw.

    python3 scripts/ci/ext_version_check.py <extension folder> <ext_id>

Exit 0: fine, or nothing to check (no git, no v* tag). Exit 1: what is wrong and how to fix it.
"""
import pathlib
import re
import subprocess
import sys

VERSION = re.compile(r"""^__version__\s*=\s*["']([^"']+)["']""", re.M)


def parse(v):
	m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", v.strip())
	return tuple(int(x) for x in m.groups()) if m else None


def next_steps(tag):
	major, minor, patch = tag
	return {(major, minor, patch + 1), (major, minor + 1, 0), (major + 1, 0, 0)}


def last_tag(folder):
	try:
		out = subprocess.run(["git", "-C", str(folder), "tag", "--list", "v*"],
			capture_output=True, text=True, check=True).stdout
	except (OSError, subprocess.CalledProcessError):
		return None
	tags = [t for t in (parse(x) for x in out.split()) if t]
	return max(tags) if tags else None


def problems(tag, version, logs):
	"""tag, version: (major, minor, patch); logs: the versions of the change-log files."""
	fix = []
	shown = ".".join(map(str, version))
	if version != tag and version not in next_steps(tag):
		fix.append(f"version {shown} is more than one step after the last release v{'.'.join(map(str, tag))}: "
			"until it is released keep one version (next patch, minor or major) and fold the change logs into it")
	newer = sorted(v for v in logs if v > tag)
	if len(newer) > 1:
		fix.append("change logs after the last release: "
			+ ", ".join(".".join(map(str, v)) for v in newer)
			+ f" — merge them into one, for {shown}, and delete the rest")
	elif newer and newer[0] != version:
		fix.append(f"the change log after the last release is for {'.'.join(map(str, newer[0]))}, "
			f"the version is {shown}: make them the same")
	return fix


def main(folder, ext_id):
	folder = pathlib.Path(folder)
	tag = last_tag(folder)
	init = folder / ext_id / "__init__.py"
	if tag is None or not init.exists():
		return 0
	m = VERSION.search(init.read_text())
	version = parse(m.group(1)) if m else None
	if version is None:
		return 0
	logs = [v for v in (parse(p.stem.replace("_", ".")) for p in (folder / ext_id / "change_log").rglob("v*.md")) if v]
	fix = problems(tag, version, logs)
	for line in fix:
		print(f"ext-version-check: {ext_id}: {line}", file=sys.stderr)
	return 1 if fix else 0


if __name__ == "__main__":
	if len(sys.argv) != 3:
		sys.exit("usage: ext_version_check.py <extension folder> <ext_id>")
	sys.exit(main(sys.argv[1], sys.argv[2]))
