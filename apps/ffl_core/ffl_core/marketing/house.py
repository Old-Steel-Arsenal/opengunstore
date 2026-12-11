"""The house style of the automatic emails' factory content: the pieces their bodies are built from.

Each function returns Jinja source for a stored template (``templating``), so a store that edits a
template edits plain HTML with inline styles. Colours come from ``brand`` (``mailer.mail_brand``):
``brand.accent`` for rules and borders, ``brand.accent_text`` wherever text sits on it or in it.
"""
from __future__ import annotations

SANS = "font-family:Helvetica,Arial,sans-serif;"
SERIF = "font-family:Georgia,'Times New Roman',serif;"
BODY_TEXT = f"{SANS}font-size:16px;line-height:1.6;color:#3a382f;"


def eyebrow(text: str) -> str:
	return (f'<p style="margin:0 0 6px 0;{SANS}font-size:11px;letter-spacing:.22em;text-transform:uppercase;'
		f'color:{{{{ brand.accent_text }}}};">{text}</p>\n')


def headline(text: str) -> str:
	return f'<p style="margin:0 0 18px 0;{SERIF}font-size:26px;line-height:1.2;font-weight:bold;color:#1c1c1c;">{text}</p>\n'


def para(text: str, last: bool = False) -> str:
	return f'<p style="margin:0 0 {24 if last else 16}px 0;{BODY_TEXT}">{text}</p>\n'


def button(url: str, label: str) -> str:
	"""A centred button to ``track(url)``; *url* is a Jinja expression."""
	return ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:8px 0 30px 0;">'
		'<tr><td align="center">\n<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
		'<td align="center" style="background-color:{{ brand.accent_text }};">'
		f'<a href="{{{{ track({url}) }}}}" style="display:inline-block;padding:15px 34px;{SANS}font-size:16px;font-weight:bold;'
		f'letter-spacing:.04em;color:#ffffff;text-decoration:none;text-transform:uppercase;">{label}</a>'
		'</td></tr></table>\n</td></tr></table>\n')


def questions(text: str, after: str = ".") -> str:
	"""The closing line under a rule: *text*, the store's reply address, *after*."""
	return ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-top:1px solid #e4e1d8;">'
		f'<tr><td style="padding-top:20px;{SANS}font-size:14px;line-height:1.6;color:#6b6759;">{text}'
		'{% if brand.reply_to %} or email <a href="mailto:{{ brand.reply_to }}" style="color:{{ brand.accent_text }};'
		'text-decoration:underline;">{{ brand.reply_to }}</a>{% endif %}' f'{after}</td></tr></table>')


def coupon(label: str, code: str, last_day: str, minimum: str, excluded: str) -> str:
	"""The personal-code panel (welcome, its reminder); each argument names the template's variable."""
	return ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:8px 0 26px 0;'
		'border:2px dashed {{ brand.accent }};background-color:#fbf8f1;">'
		f'<tr><td align="center" style="padding:20px 18px 18px 18px;{SANS}">\n'
		'<p style="margin:0 0 9px 0;font-size:11px;letter-spacing:.22em;text-transform:uppercase;color:{{ brand.accent_text }};">'
		'Your signup gift</p>\n'
		f'<p style="margin:0 0 12px 0;font-size:23px;line-height:1.25;font-weight:bold;color:#1c1c1c;">{{{{ {label} }}}} your first order</p>\n'
		'<p style="margin:0;font-size:26px;line-height:1.1;font-weight:bold;letter-spacing:.08em;color:#1c1c1c;'
		f'font-family:Courier,monospace;background-color:#ffffff;border:1px solid #e0dbcd;padding:12px 16px;">{{{{ {code} }}}}</p>\n'
		f'{{% if {last_day} %}}<p style="margin:12px 0 0 0;font-size:14px;font-weight:bold;color:#8a2e2e;">'
		f'Expires {{{{ {last_day} }}}}</p>\n{{% endif %}}'
		f'{{% if {minimum} or {excluded} %}}<p style="margin:8px 0 0 0;font-size:12px;line-height:1.5;color:#6b6759;">'
		f'{{% if {minimum} %}}Valid on orders over {{{{ {minimum} }}}}.{{% endif %}}'
		f'{{% if {excluded} %}} A small number of products are excluded.{{% endif %}}</p>\n{{% endif %}}'
		'<p style="margin:4px 0 0 0;font-size:12px;line-height:1.5;color:#6b6759;">Single use, tied to this email address.</p>\n'
		'</td></tr></table>\n')
