'use strict';
// View PDF on a 4473 (ffl.open4473Pdf in ffl_core.bundle.js): when the server refuses, the clerk reads the server's
// own title and message. The bundle is desk code that does not load under Node, so the function is run alone.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const BUNDLE = fs.readFileSync(path.join(__dirname, '../../public/js/ffl_core.bundle.js'), 'utf8');
const [code] = BUNDLE.match(/ffl\.open4473Pdf = [\s\S]*?\n};\n/);

// What the page shows for a refusal carrying these messages (Frappe's _server_messages).
async function shown(messages) {
	const said = [];
	const ctx = { ffl: {}, __: (s) => s, encodeURIComponent, window: { open: () => ({ close() {} }) },
		frappe: { msgprint: (m) => said.push(m) },
		fetch: async () => ({ ok: false, headers: { get: () => 'application/json' },
			json: async () => ({ _server_messages: JSON.stringify(messages.map((m) => JSON.stringify(m))) }) }) };
	vm.runInNewContext(code, ctx);
	await ctx.ffl.open4473Pdf('LOG-1');
	assert.strictEqual(said.length, 1);
	return [said[0].title, said[0].message];
}

test('a refusal keeps the title the server gave it', async () => {
	for (const title of ['No 4473 PDF', 'FastBound unavailable', '4473 not found']) {
		assert.deepStrictEqual(await shown([{ title, message: 'What happened.' }]), [title, 'What happened.']);
	}
});

test('a refusal without a title of its own, or without a message, is about the 4473 PDF', async () => {
	// Frappe titles a message "Message" when the server named none.
	assert.deepStrictEqual(await shown([{ title: 'Message', message: '4473s require the Sales User role or above.' }]),
		['4473 PDF', '4473s require the Sales User role or above.']);
	assert.deepStrictEqual(await shown([]), ['4473 PDF', 'The 4473 PDF could not be opened.']);
});
