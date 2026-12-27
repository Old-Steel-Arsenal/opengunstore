"""Check the words and the look of our own screens (docs/developers/ui-style.md).

The people who read these screens are counter clerks. This check fails on the habits that make a screen
hard to read or look generated: a dash where a full stop belongs, "3 order(s)", words in capitals for
emphasis, an emoji or a tick used as an icon, small-capital labels, colours that ignore the theme.

It reads string literals in our JavaScript and Vue files, the strings Python hands to the user (`_()`,
`frappe.throw`, `frappe.msgprint`), DocType and custom field labels and help texts, and the public pages.
Comments, tests, patches, release notes, logs and e-mail designs are not read.

    python3 scripts/ci/ui_text.py            # check the tree, exit 1 on a finding
    python3 scripts/ci/ui_text.py PATH ...   # check some files
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

SKIP = re.compile(
	r"/tests/|/test_|\.test\.js$|/patches/|/dist/|/change_log/|/node_modules/|api_catalog\.json$"
	r"|/marketing/|/templates/emails/|/print_format/|/public/crm_ui/"
)

# rule id -> (pattern, what to do instead)
WORD_RULES = {
	"dash": (
		re.compile(r"\w[^\S\n]*[\u2013\u2014](?!\d)|[\u2013\u2014][^\S\n]*[A-Za-z{$]"),
		"no dash as punctuation: end the sentence, or use a comma or a colon",
	),
	"plural": (
		re.compile(r"\w\(s\)|\((?:es|ies)\)"),
		'write the real plural: ffl.count(n, "order", "orders") in JavaScript, ffl_core.utils.count(...) in Python',
	),
	"capitals": (
		re.compile(
			r"(?<![\w{.-])(?:NOT|ONLY|FULL|UNKNOWN|MUST|NEVER|ALWAYS|EVERY|BEFORE|AFTER|WITHOUT|BOTH|ALREADY|SHIPPING"
			r"|EXACTLY|WARNING|IMPORTANT|DO NOT|CANNOT)(?![\w}.-])"
		),
		"no capitals for emphasis: put the important fact first",
	),
	"glyph": (
		re.compile("[\u2600-\u26ff\u2700-\u27bf\u2b50\u25d0\u25b8\u25b2\u25cf\U0001f300-\U0001faff]"),
		"no emoji or symbol as an icon: use a word, or frappe.utils.icon()",
	),
	"phrase": (
		re.compile(
			r"\b(?:simply|seamless(?:ly)?|effortless(?:ly)?|at a glance|good news|all set|oops|hooray|heads up|rest assured)\b",
			re.I,
		),
		"say the fact without the filler",
	),
}
CSS_RULES = {
	"small-caps": (
		re.compile(r"text-transform:\s*uppercase|letter-spacing:\s*\.?0?\.\d+em|letter-spacing:\s*[\d.]+px"),
		"no small capitals or spaced-out letters: a plain label reads faster",
	),
	"colour": (
		re.compile(r"(?<!&)#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b(?=\s*[;\"'!,) }]|$)"),
		"use a Frappe colour variable (var(--text-muted), var(--red-600), ...): a fixed colour breaks dark mode",
	),
}
# Files whose look is their own: the customer's screen, the signing and payment pages, the mail frame.
OWN_LOOK = re.compile(r"/customer_display/|/agreement/|/www/|/crm_ui/src/(?:mail\.js|index\.css)|signing_terminal\.js$")
ALLOW = re.compile(r"ui-text: ok")  # on the line, with the reason


def js_strings(source: str) -> list[tuple[int, str, str]]:
	"""(line, quote, text) of every string and template literal; comments and regexes are skipped."""
	out, i, n, line = [], 0, len(source), 1
	stack: list[int] = []  # brace depth inside each open template expression
	last = ""  # last significant character, to tell a regex from a division

	def template(i: int, line: int) -> tuple[int, int, bool]:
		"""Read template text from i up to a closing backtick (True) or a `${` (False)."""
		start, begin, buf = line, i, []
		while i < n:
			c = source[i]
			if c == "\\":
				buf.append(source[i:i + 2]); i += 2; continue
			if c == "`" or source.startswith("${", i):
				if buf:
					out.append((start, "`", "".join(buf)))
				return (i + 1, line, True) if c == "`" else (i + 2, line, False)
			if c == "\n":
				line += 1
				buf.append(c)
				out.append((start, "`", "".join(buf)))
				buf, start = [], line
			else:
				buf.append(c)
			i += 1
		return i, line, True

	while i < n:
		c = source[i]
		if c == "\n":
			line += 1; i += 1; continue
		if c.isspace():
			i += 1; continue
		if source.startswith("//", i):
			i = source.find("\n", i)
			if i < 0:
				break
			continue
		if source.startswith("/*", i):
			end = source.find("*/", i + 2)
			end = n if end < 0 else end + 2
			line += source.count("\n", i, end); i = end; continue
		if c in "'\"":
			j = i + 1
			while j < n and source[j] != c:
				j += 2 if source[j] == "\\" else 1
			out.append((line, c, source[i + 1:j]))
			line += source.count("\n", i, j); i = j + 1; last = c; continue
		if c == "`":
			i, line, closed = template(i + 1, line)
			if not closed:
				stack.append(0)
			last = "`"; continue
		if c == "/" and (last in "(,=:[!&|?{};+" or not last or source[max(0, i - 8):i].rstrip().endswith("return")):
			j, inside = i + 1, False
			while j < n and source[j] != "\n" and (inside or source[j] != "/"):
				if source[j] == "\\":
					j += 1
				elif source[j] == "[":
					inside = True
				elif source[j] == "]":
					inside = False
				j += 1
			i = j + 1; last = "/"; continue
		if stack and c == "{":
			stack[-1] += 1
		elif stack and c == "}":
			if stack[-1] == 0:
				stack.pop()
				i, line, closed = template(i + 1, line)
				if not closed:
					stack.append(0)
				last = "`"; continue
			stack[-1] -= 1
		last = c; i += 1
	return out


def py_strings(source: str) -> list[tuple[int, str, str]]:
	"""(line, "", text) of the strings Python shows a user."""
	out = []
	shown = {"_", "_lt", "throw", "msgprint", "show_alert"}
	for node in ast.walk(ast.parse(source)):
		if not isinstance(node, ast.Call) or not node.args:
			continue
		name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
		if name not in shown:
			continue
		for part in ast.walk(node.args[0]):
			if isinstance(part, ast.Constant) and isinstance(part.value, str):
				out.append((part.lineno, "", part.value))
	return sorted(set(out))


def json_strings(source: str) -> list[tuple[int, str, str]]:
	"""(line, "", text) of labels and help texts in DocType, custom field and page files."""
	try:
		json.loads(source)
	except ValueError:
		return []
	out = []
	for no, text in enumerate(source.splitlines(), 1):
		m = re.match(r'\s*"(?:label|description|title)": (".*?"),?$', text)
		if m:
			out.append((no, "", json.loads(m.group(1))))
	return out


def html_strings(source: str) -> list[tuple[int, str, str]]:
	text = re.sub(r"<!--.*?-->|\{#.*?#\}|<(script|style)\b.*?</\1>",
	              lambda m: "\n" * m.group(0).count("\n"), source, flags=re.S)
	return [(no, "", re.sub(r"\{%.*?%\}", "", row)) for no, row in enumerate(text.splitlines(), 1)]


def vue_strings(source: str) -> list[tuple[int, str, str]]:
	script = re.search(r"<script\b[^>]*>(.*?)</script>", source, re.S)
	out = html_strings(source)
	if script:
		offset = source.count("\n", 0, script.start(1))
		out += [(no + offset, quote, text) for no, quote, text in js_strings(script.group(1))]
	return out


READERS = {".js": js_strings, ".vue": vue_strings, ".py": py_strings, ".json": json_strings, ".html": html_strings,
           ".css": lambda source: [(no, "`", row) for no, row in enumerate(source.splitlines(), 1)]}


def find(path: str, source: str) -> list[tuple[int, str, str]]:
	"""(line, rule, text) for every breach in one file."""
	suffix = Path(path).suffix
	if suffix not in READERS:
		return []
	lines, hits = source.splitlines(), []
	for no, quote, text in READERS[suffix](source):
		if no <= len(lines) and ALLOW.search(lines[no - 1]):
			continue
		if suffix != ".css":
			hits += [(no, rule, text) for rule, (pattern, _fix) in WORD_RULES.items() if pattern.search(text)]
		if suffix in (".js", ".css", ".vue") and not OWN_LOOK.search(path):
			hits += [(no, rule, text) for rule, (pattern, _fix) in CSS_RULES.items() if pattern.search(text)]
	return hits


def tracked() -> list[str]:
	names = subprocess.run(["git", "ls-files", "apps"], cwd=REPO, capture_output=True, text=True, check=True).stdout
	return [name for name in names.splitlines() if Path(name).suffix in READERS and not SKIP.search("/" + name)]


def main(argv: list[str]) -> int:
	paths = argv or tracked()
	found = 0
	for path in paths:
		for no, rule, text in find(path, (REPO / path).read_text(encoding="utf-8")):
			found += 1
			fix = (WORD_RULES.get(rule) or CSS_RULES[rule])[1]
			print(f"{path}:{no}: {rule}: {' '.join(text.split())[:110]!r}\n    {fix}")
	if found:
		print(f"ui_text: {found} finding(s); see docs/developers/ui-style.md", file=sys.stderr)
		return 1
	print(f"ui_text: clean ({len(paths)} files)", file=sys.stderr)
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
