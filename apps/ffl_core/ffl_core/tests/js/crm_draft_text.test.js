'use strict';
// Draft reply in a mail composer (crm/draft_text.js): what goes into the box, and what the draft replaces.
const test = require('node:test');
const assert = require('node:assert');

const load = import('../../crm/draft_text.js');

// ProseMirror nodes as far as the file reads them.
function el(name, children = [], attrs = {}) {
	const inline = ['image', 'hardBreak'].includes(name);
	return {
		type: { name, spec: {} }, attrs, marks: [], isText: false, isInline: inline, isLeaf: inline || name === 'horizontalRule',
		inlineContent: name === 'paragraph', forEach: (fn) => children.forEach((c) => fn(c)),
		get textContent() { return children.map((c) => c.textContent).join(''); }, nodeSize: 1,
		toJSON: () => ({ type: name, ...(children.length ? { content: children.map((c) => c.toJSON()) } : {}) }),
	};
}
const words = (text, href) => ({
	type: { name: 'text', spec: {} }, text, textContent: text, isText: true, isLeaf: true, marks: href ? [{ type: { name: 'link' }, attrs: { href } }] : [],
	forEach() {}, toJSON: () => ({ type: 'text', text }),
});
const p = (...children) => el('paragraph', children.map((c) => (typeof c === 'string' ? words(c) : c)));
const docOf = (...nodes) => ({ forEach: (fn) => nodes.forEach((n, i) => fn(n, i)) });
// An editor whose chain writes down what it is asked.
function editor() {
	const calls = [];
	const chain = { insertContentAt: (at, content) => { calls.push([at, content]); return chain; } };
	return { calls, chain: () => chain };
}

test('what is typed above the quote, without it and without the signature', async () => {
	const { draftBlocks, draftTyped } = await load;
	const doc = docOf(p('bolt operat'), p(), p('Pat'), p('The store'), el('blockquote', [p('On Monday Sam wrote:')]));
	assert.strictEqual(draftTyped(draftBlocks(doc, 4, 'Pat\nThe store')), 'bolt operat');
	assert.strictEqual(draftTyped(draftBlocks(doc, 4, '')), 'bolt operat\n\nPat\nThe store');
	assert.strictEqual(draftTyped(draftBlocks(docOf(p(), p('Pat'), p('The store')), 3, 'PatThe store')), '');
});

test('lists, line breaks and links as plain text; pictures and tables say nothing', async () => {
	const { draftText } = await load;
	assert.strictEqual(draftText(p('one', el('hardBreak'), 'two')), 'one\ntwo');
	assert.strictEqual(draftText(el('bulletList', [el('listItem', [p('a')]), el('listItem', [p('b')])])), 'a\nb');
	assert.strictEqual(draftText(p('see ', words('this', 'https://x.test/a'))), 'see this (https://x.test/a)');
	assert.strictEqual(draftText(p(words('x.test/a', 'https://x.test/a'))), 'x.test/a');
	assert.strictEqual(draftText(p('look', el('image'))), 'look');
	assert.strictEqual(draftText(el('table', [p('cell')])), '');
});

test('the box: what is typed; for a draft of ours, the points it was written from', async () => {
	const { draftPoints } = await load;
	const last = { text: 'Hi Sam,\n\nYes, it is in stock.\n\nBest regards,\nTest Store', points: 'yes' };
	assert.strictEqual(draftPoints('ye', null), 'ye');
	assert.strictEqual(draftPoints(last.text, last), 'yes');
	assert.strictEqual(draftPoints(last.text.replace('Yes, it is', 'It is still'), last), 'yes');
	assert.strictEqual(draftPoints('tell him Friday', last), 'tell him Friday');   // typed over it
	assert.strictEqual(draftPoints('', last), '');
	const outline = { text: 'Hi Sam,\n\n1. price:\n2. shipping:', points: '' };
	assert.strictEqual(draftPoints(outline.text, outline), '');
	assert.strictEqual(draftPoints('Hi Sam,\n\n1. price: $20\n2. shipping: free', outline), 'Hi Sam,\n\n1. price: $20\n2. shipping: free');
});

test('the draft takes the place of the text; the signature, pictures and tables stay', async () => {
	const { draftBlocks, draftPlace } = await load;
	const image = el('image');
	const table = el('table', [p('cell')]);
	const doc = docOf(p('ye', image), table, p('Pat'));
	let ed = editor();
	draftPlace(ed, 3, draftBlocks(doc, 3, 'Pat'), '<p>Draft</p>', 'ye');
	assert.deepStrictEqual(ed.calls, [
		[{ from: 0, to: 3 }, [{ type: 'paragraph', content: [{ type: 'image' }] }, table.toJSON(), p('Pat').toJSON()]],
		[0, '<p>Draft</p>'],
	]);
	ed = editor();
	draftPlace(ed, 1, draftBlocks(docOf(p('ye')), 1, ''), '<p>Draft</p>', 'ye');
	assert.deepStrictEqual(ed.calls, [[{ from: 0, to: 1 }, '<p>Draft</p>']]);
});

test('something typed that was not in the box stays under the draft', async () => {
	const { draftBlocks, draftPlace } = await load;
	const ed = editor();
	draftPlace(ed, 1, draftBlocks(docOf(p('typed since')), 1, ''), '<p>Draft</p>', '');
	assert.deepStrictEqual(ed.calls, [[{ from: 0, to: 1 }, [p('typed since').toJSON()]], [0, '<p>Draft</p>']]);
});
