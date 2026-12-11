"""Marketing mail whose text is stored, not shipped with the code: a Marketing Template, or a campaign's
copy of one (:class:`Stored`).

A stored template is written by staff and by the connector and rendered on the server for every
recipient, so it is treated as input:

* **rendered in a sandbox** (:func:`render`): Jinja's ``ImmutableSandboxedEnvironment``, autoescaped,
  an undefined name is an error. The only names a template can reach are ``contact`` (the one
  recipient's ``first_name``, ``last_name``, ``email``), ``brand`` (the store), ``track(url)`` and the
  send's own variables. There is no ``frappe``, no Jinja global, no ``safe`` filter, and no
  ``include`` / ``import`` / ``extends`` / ``autoescape`` tag;
* **checked when saved** (:func:`problems`): it renders with its sample values; every link is an
  ``<a href="{{ track(url) }}">`` to an http(s) address, or a ``mailto:`` one address; every image is an http(s) address; and it
  keeps to what mail clients render (:data:`REFUSED_TAGS`, no flex or grid layout, no media query,
  pseudo-class, ``@import`` or ``@font-face`` in a ``<style>``, no named character reference outside
  HTML 4);
* **only the body**: the store's name, postal address and the unsubscribe link are the shell's
  (``templates/marketing/base.html``), which the mailer wraps around it. A template cannot leave them
  out and cannot reach them.

Colour contrast is not checked: a template's colours come from inline styles, ``<style>`` rules and
background images together, and a check that reads only some of those would pass mail it should not.
"""
from __future__ import annotations

import html.entities
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

import frappe
from bs4 import BeautifulSoup
from frappe import _
from jinja2 import StrictUndefined, TemplateSyntaxError, nodes
from jinja2.sandbox import ImmutableSandboxedEnvironment, SecurityError
from markupsafe import Markup

from ffl_core.marketing.contacts import plain_text
from ffl_core.marketing.track import is_web_url

TEMPLATE = "Marketing Template"
# What a template's context always holds; a send's variables may not use these names.
RESERVED = ("contact", "brand", "track")
SUBJECT_CAP = 250
# The recipient a template is checked and previewed with when no real one is named.
SAMPLE_CONTACT = {"first_name": "Alex", "last_name": "Sample", "email": "alex.sample@example.com"}
# Tags no mail client runs or shows, or that pull in something from outside the mail.
REFUSED_TAGS = ("script", "iframe", "object", "embed", "form", "link", "base")
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,59}$")
_FORBIDDEN_NODES = (nodes.Extends, nodes.Include, nodes.Import, nodes.FromImport, nodes.EvalContextModifier)
_PADDING = ("ljust", "rjust", "center", "zfill", "expandtabs", "format", "format_map")   # str methods that take a width
_TRACKED = "mkt-tracked:"   # what track() answers while a template is being checked
_ENTITY = re.compile(r"&([A-Za-z][A-Za-z0-9]*);")
_LAYOUT = re.compile(r"display\s*:\s*(?:inline-)?(flex|grid)\b", re.IGNORECASE)
_AT_RULE = re.compile(r"@(media|import|font-face)\b", re.IGNORECASE)
_CSS_PRELUDE = re.compile(r"([^{};]*)\{")   # what stands before each "{": a selector list, or an at-rule
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


class TemplateError(frappe.ValidationError):
	"""A stored template that cannot be rendered, or that does something a template may not."""


@dataclass(frozen=True)
class Stored:
	"""A stored mail: Jinja source for the subject, the inbox preview line and the body."""

	subject: str
	preheader: str
	body: str


@dataclass(frozen=True)
class Rendered:
	"""A stored mail rendered for one recipient: the subject as one line of plain text, the preheader and
	the body as HTML."""

	subject: str
	preheader: Markup
	body: Markup


class _Sandbox(ImmutableSandboxedEnvironment):
	"""Jinja's sandbox, plus: ``*`` and ``%`` only between numbers, no ``**``, and no padding of a string
	to a width (``"x" * 10**9``, ``"%999999999d" % 1`` and ``"x".ljust(999999999)`` are each a string the
	size of the server's memory in one expression)."""

	intercepted_binops = frozenset(("*", "**", "%"))

	def call_binop(self, context, operator, left, right):
		numbers = isinstance(left, (int, float)) and isinstance(right, (int, float))
		if operator == "**" or not numbers:
			raise SecurityError(f"{operator} is not available in a marketing template")
		return super().call_binop(context, operator, left, right)

	def wrap_str_format(self, value):   # Jinja hands out str.format before it asks is_safe_attribute
		if super().wrap_str_format(value) is None:
			return None

		def refused(*args, **kwargs):   # "{:>999999999}".format("x")
			raise SecurityError("format is not available in a marketing template")
		return refused

	def is_safe_attribute(self, obj, attr, value):
		if isinstance(obj, str) and attr in _PADDING:
			return False
		return super().is_safe_attribute(obj, attr, value)


@lru_cache(maxsize=2)
def _env(autoescape: bool) -> _Sandbox:
	env = _Sandbox(autoescape=autoescape, undefined=StrictUndefined)
	env.globals.clear()        # range, dict, lipsum, cycler, joiner, namespace
	env.filters.pop("safe")    # a contact's name printed unescaped
	for name in ("center", "format", "indent"):   # a width, as the padding methods take
		env.filters.pop(name)
	return env


@lru_cache(maxsize=64)
def _compiled(source: str, autoescape: bool):
	env = _env(autoescape)
	tree = env.parse(source)
	for node in tree.find_all(_FORBIDDEN_NODES):
		raise SecurityError(f"line {node.lineno}: {type(node).__name__.lower()} is not available in a marketing template")
	return env.from_string(source)


def _render(source: str, context: dict, *, autoescape: bool, part: str) -> str:
	try:
		return _compiled(source or "", autoescape).render(context)
	except TemplateSyntaxError as error:
		raise TemplateError(_("The {0} has a template error on line {1}: {2}").format(part, error.lineno, error.message)) from error
	except Exception as error:   # undefined name, sandbox refusal, a filter given the wrong type
		raise TemplateError(_("The {0} does not render: {1}").format(part, plain_text(str(error), 300)
			or type(error).__name__)) from error


def stored(name: str) -> Stored:
	"""The Marketing Template *name* as it is saved now."""
	row = frappe.db.get_value(TEMPLATE, name, ["subject", "preheader", "body"], as_dict=True)
	if not row:
		frappe.throw(_("No marketing template {0}.").format(frappe.utils.escape_html(str(name))), frappe.DoesNotExistError)
	return Stored(row.subject or "", row.preheader or "", row.body or "")


def variables(value) -> dict:
	"""A send's variables (or a template's sample values) as a dict, from a dict or its JSON. Refused
	unless it is one object whose keys are names a template can print and none of :data:`RESERVED`."""
	if isinstance(value, str):
		try:
			value = frappe.parse_json(value) if value.strip() else {}
		except ValueError:
			frappe.throw(_("Variables must be a JSON object, like {\"code\": \"SPRING10\"}."), TemplateError)
	value = {} if value is None else value
	if not isinstance(value, dict):
		frappe.throw(_("Variables must be a JSON object, like {\"code\": \"SPRING10\"}."), TemplateError)
	for key in value:
		if not isinstance(key, str) or not _NAME.match(key) or key in RESERVED:
			frappe.throw(_("{0} cannot be a variable's name.").format(frappe.utils.escape_html(plain_text(str(key), 60))),
				TemplateError)
	return dict(value)


def render(content: Stored, values: dict | None, *, contact: dict, brand: dict, track: Callable[[str], str]) -> Rendered:
	"""*content* for one recipient. Raises :class:`TemplateError` when a part does not render or the
	subject comes out empty.

	Args:
	    content: The stored subject, preheader and body.
	    values: The send's variables (:func:`variables`).
	    contact: The recipient; only ``first_name``, ``last_name`` and ``email`` reach the template.
	    brand: The store (``mailer.mail_brand``).
	    track: ``track(url)`` for the template's links.
	"""
	context = {**(values or {}),
		"contact": {key: contact.get(key) or "" for key in ("first_name", "last_name", "email")},
		"brand": dict(brand), "track": track}
	subject = plain_text(_render(content.subject, context, autoescape=False, part="subject"), SUBJECT_CAP)
	if not subject:
		raise TemplateError(_("The subject is empty."))
	return Rendered(subject,
		Markup(_render(content.preheader, context, autoescape=True, part="preview line").strip()),
		Markup(_render(content.body, context, autoescape=True, part="body")))


def problems(content: Stored, values: dict | None, *, contact: dict | None = None, brand: dict | None = None) -> list[str]:
	"""Why *content* may not be saved or sent, one sentence each; empty when it may. Rendered with
	*values* for *contact* (:data:`SAMPLE_CONTACT` by default), the way :func:`render` does, with a
	``track()`` that records what it was given."""
	tracked: list[str] = []

	def track(url) -> str:
		tracked.append(str(url or ""))
		return f"{_TRACKED}{len(tracked) - 1}"

	try:
		out = render(content, values, contact=contact or SAMPLE_CONTACT, brand=brand or _brand(), track=track)
	except TemplateError as error:
		return [str(error)]
	found: list[str] = []
	if not out.body.strip():
		found.append(_("The body is empty."))
	if BeautifulSoup(out.preheader, "html.parser").find(True):
		found.append(_("The preview line is one line of text, without HTML tags."))
	found += _markup_problems(str(out.body), tracked)
	return list(dict.fromkeys(found))


def check(content: Stored, values: dict | None, **kwargs) -> None:
	"""Raise :class:`TemplateError` listing :func:`problems`, when there are any."""
	found = problems(content, values, **kwargs)
	if found:
		frappe.throw("<br>".join(frappe.utils.escape_html(line) for line in found), TemplateError,
			title=_("This template cannot be used"))


def _brand() -> dict:
	from ffl_core.marketing.mailer import mail_brand

	return mail_brand()


def _markup_problems(body: str, tracked: list[str]) -> list[str]:
	found: list[str] = []
	for name in sorted({m.group(1) for m in _ENTITY.finditer(body)} - set(html.entities.name2codepoint)):
		found.append(_("&{0}; is not shown by every mail client. Use the character itself or a numeric reference.").format(name))
	soup = BeautifulSoup(body, "html.parser")
	for tag in soup.find_all(REFUSED_TAGS):
		found.append(_("<{0}> does not work in email.").format(tag.name))
	for link in soup.find_all("a"):
		found.append(_link_problem(link.get("href"), tracked))
	for image in soup.find_all("img"):
		if not is_web_url(image.get("src")):
			found.append(_("An image's address must start with http:// or https://: {0}").format(_shown(image.get("src"))))
	for tag in soup.find_all(style=True):
		if _LAYOUT.search(tag["style"]):
			found.append(_("Lay the mail out with tables: mail clients drop display:flex and display:grid."))
	for sheet in soup.find_all("style"):
		found += _stylesheet_problems(sheet.get_text())
	return [line for line in found if line]


def _link_problem(href, tracked: list[str]) -> str | None:
	href = href.strip() if isinstance(href, str) else ""
	if not href or href == "#":
		return _("A link goes nowhere: give every <a> an href=\"{{ track(url) }}\".")
	if href.lower().startswith("mailto:"):   # a reply address: nothing to track
		address = href[len("mailto:"):]
		return None if frappe.utils.validate_email_address(address) == address else \
			_("A mailto: link must hold one email address: {0}").format(_shown(href))
	if _TRACKED in href:
		index = href[len(_TRACKED):] if href.startswith(_TRACKED) else ""
		if not index.isdigit() or int(index) >= len(tracked):
			return _("Write a link as href=\"{{ track(url) }}\", with nothing before or after it.")
		target = tracked[int(index)]
		return None if is_web_url(target) else _("A link must go to an http:// or https:// address: {0}").format(_shown(target))
	if not is_web_url(href):
		return _("A link must go to an http:// or https:// address: {0}").format(_shown(href))
	return _("Write a link as href=\"{{ track(url) }}\": {0}").format(_shown(href))


def _stylesheet_problems(css: str) -> list[str]:
	found: list[str] = []
	css = _CSS_COMMENT.sub("", css)
	for rule in sorted({m.group(1).lower() for m in _AT_RULE.finditer(css)}):
		found.append({
			"media": _("Mail clients drop media queries: remove @media from <style>."),
			"import": _("A mail cannot load a stylesheet or a font from outside: remove @import."),
			"font-face": _("A mail cannot load a font from outside: remove @font-face."),
		}[rule])
	if _LAYOUT.search(css):
		found.append(_("Lay the mail out with tables: mail clients drop display:flex and display:grid."))
	if any(":" in prelude for prelude in _CSS_PRELUDE.findall(css) if not prelude.strip().startswith("@")):
		found.append(_("Mail clients drop pseudo-classes such as :hover: remove them from <style>."))
	return found


def _shown(value) -> str:
	return plain_text(str(value if value is not None else ""), 80) or _("(empty)")
