'use strict';
// A link to a Desk page stays inside the Desk: Frappe reloads the whole page for an /app/ address, and what was typed on
// the page before is gone. Our screens, the extensions and messages from the server all build such links.
const test = require('node:test');
const assert = require('node:assert');
const { makeDesk, runBlock } = require('./register_harness.js');

// Clicks a link to `href` while `route` is open; the answer is the link as Frappe's own click handler then sees it.
function click(href, route = 'receive-goods') {
	const { sandbox } = makeDesk();
	const heard = [];
	sandbox.document.addEventListener = (event, fn, capture) => heard.push({ event, fn, capture });
	sandbox.location.host = 'pos.test';
	sandbox.frappe.get_route = () => [route];
	runBlock('(function keepDeskLinksInside() {', sandbox);
	assert.deepStrictEqual(heard.map((h) => [h.event, h.capture]), [['click', true]], 'heard before Frappe, whose handler is on the body');
	const link = href && Object.assign(new URL(href, 'http://pos.test/desk/receive-goods'), { target: '' });
	heard[0].fn({ target: { closest: (sel) => (sel === 'a[href]' ? link : null) } });
	return link && { url: link.href, target: link.target };
}

test('an /app/ link opens inside the Desk, with its query and tab', () => {
	assert.deepStrictEqual(click('/app/item/A%2FB?x=1#pricing'), { url: 'http://pos.test/desk/item/A%2FB?x=1#pricing', target: '' });
	assert.deepStrictEqual(click('http://pos.test/app/todo'), { url: 'http://pos.test/desk/todo', target: '' });
});

test('on the register it opens a new tab: the register starts over when it is left', () => {
	assert.deepStrictEqual(click('/app/customer/C-1', 'point-of-sale'), { url: 'http://pos.test/desk/customer/C-1', target: '_blank' });
});

test('every other link is left alone', () => {
	for (const href of ['/desk/item/A', '/files/app/a.pdf', '/apps', 'https://elsewhere.test/app/item/A', '#']) {
		assert.deepStrictEqual(click(href, 'point-of-sale'), { url: new URL(href, 'http://pos.test/desk/receive-goods').href, target: '' });
	}
	assert.strictEqual(click(null), null, 'a click beside a link');
});
