# How our screens read and look

Who reads the screen: a counter clerk or a store manager in a US gun shop. They know guns and retail. They do not know
ERPNext, Frappe, accounting or programming. They are standing up, with a customer in front of them.

The screens look like Frappe v16 Desk: white, black primary button, grey controls, Inter. Keep that. It is a tool for
the counter, not a dashboard to look at.

## Words
1. The layout does the explaining. No subtitle under a title, no sentence that repeats what the numbers beside it say, no
   help line that restates its label, no "Click a row to see its lines". Keep a sentence only where leaving it out makes
   someone do the wrong thing (money moves twice, a gun leaves without its form, a record cannot be undone). One sentence,
   about 15 words.
2. An error or a confirmation says what happened, then what to do. Two short sentences. No internals ("slice", "residue",
   "re-arm", "armed", "leg", "mirror", "token", "payload", "idempotent", "atomic", "reconcile the residue", doctype names,
   ledger accounts on a clerk's screen).
3. No em dash or en dash as punctuation in UI text. Use a period, a comma, a colon, or two controls. A dash between two
   numbers (a range) and a lone dash in an empty table cell are fine.
4. No capitals for emphasis (NOT, FULL, UNKNOWN, ALL). Put the important fact first instead. Bold only the thing to press
   or the amount.
5. No "(s)". Use `ffl.count(n, 'order', 'orders')` in JavaScript, `ffl_core.utils.count(n, "order", "orders")` in Python.
6. No emoji and no glyphs used as icons (✓ ⚠ 📝 ★ ✕ ▸ ◐). A state is a word; a close button is `frappe.utils.icon('x')`;
   a warning is the text itself in orange.
7. Sentence case for buttons, titles and labels on our own pages, except names of things ("Form 4473", "Point of Sale").
   Do not rename a button, field, status or menu item that already reads fine: the docs, the training and the MCP
   connector quote them. Rename only what a clerk cannot understand.
8. No stock phrases: "simply", "just", "easily", "at a glance", "Good news", "you're all set", "Nothing is waiting on
   anyone right now", "X, not Y", three-part lists for rhythm. An empty list says "No open orders." and stops.

## Look
9. One black primary button per view: the thing people came to do. Refresh, Close, Back and Print are never primary.
   A settings page has two: Save, and Test Connection (or Verify Our FFL), pressed after every change there.
10. Colour means someone has to act. Red: stop or overdue. Orange: needs a person. Green only for a final good state in a
    list where the other states are also shown. Neutral facts (Individual, GunBroker, a serial number, a count) are plain
    text, not pills.
11. Use Frappe's own components, not page-made copies: a state is `frappe.ui.badge.html({label, theme})` (gray, blue, green,
    amber, red); switching a view or filter is `new frappe.ui.TabButtons({options, value, on_change, label})` (never a row of
    buttons with a black active one); buttons are `btn btn-primary / btn-default / btn-xs`. Delete the page CSS they replace.
    On ERPNext's own POS screen keep its look.
12. No small capitals, no letter-spacing, no eyebrow label above a title, no initials in a circle, no monospaced serials or
    times, no card inside a card, no icon in a tinted square.
13. Colours, radius and shadow come from Frappe variables (`var(--text-muted)`, `var(--border-color)`,
    `var(--border-radius-md)`). No hex values in page CSS. This is also what makes dark mode work.
14. Numbers people compare are right aligned with `font-variant-numeric: tabular-nums`. A quantity has no decimals unless
    it has a fraction. A percentage has one decimal. A time has no seconds.
15. Text a person must read is never cut off with an ellipsis at a 1366 px wide window: a date, an amount, a document
    number, a serial number.
16. Anything clickable is a real `<button>` or `<a href>`, reachable with Tab, with a visible focus ring. An icon-only
    button has a `title` and an `aria-label`. An input has a label.

## Leave alone in a wording change
- Legal and compliance wording: ATF, NICS and Form 4473 terms, agreement templates, consent and signature text, tax
  exemption text, receipts' legal lines, unsubscribe text.
- Values stored in the database (Select options, statuses, fieldnames, DocType names, Print Format names), API parameters,
  log and Error Log titles that alerts or tests match on, and text sent to FastBound, GunBroker, WooCommerce or Payroc.
- Behaviour. A screen change may not change what is saved, charged, printed or sent.

## The check

`python3 scripts/ci/ui_text.py` finds what a pattern can find: dashes, "(s)", capitals, symbols used as icons, small capitals
and fixed colours. CI runs it over the whole tree. A line that has a good reason carries a comment `ui-text: ok, <reason>`.
What needs judgement (a sentence that only repeats the screen, a second primary button) is for the author and the reviewer:
open the page at 1366 px and read it as a clerk with a customer waiting.
