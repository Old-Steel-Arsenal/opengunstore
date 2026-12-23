'use strict';
// Extensions' parcels in the Receive Goods Incoming panel: only switched-on extensions
// are asked, and one that fails keeps its last known rows and is marked failed (an empty
// answer would read "Nothing on the way.").
const test = require('node:test');
const assert = require('node:assert');
const { rgLoadShipments } = require('../../ffl_core/page/receive_goods/receive_goods.js');
const { createRegistry } = require('../../public/js/extensions_registry.js');

const boot = { gunshop_extensions: { on: { enabled: true }, bad: { enabled: true }, off: { enabled: false }, plain: { enabled: true } } };

test('only switched-on extensions that list shipments are asked', async () => {
	const reg = createRegistry();
	reg.register('on', { incomingShipments: { label: 'Consignment', load: async () => [{ ref: 'C-1' }] } });
	reg.register('off', { incomingShipments: { label: 'Off', load: () => { throw new Error('asked'); } } });
	reg.register('plain', {});
	assert.deepStrictEqual(await rgLoadShipments(reg, boot),
		[{ id: 'on', label: 'Consignment', shipments: [{ ref: 'C-1' }], failed: false }]);
	assert.deepStrictEqual(await rgLoadShipments(undefined, boot), []);
});

test('a failing extension keeps its last rows and does not hide the others', async () => {
	const reg = createRegistry();
	reg.register('bad', { incomingShipments: { label: 'Bad', load: () => { throw new Error('down'); } } });
	reg.register('on', { incomingShipments: { label: 'Consignment', load: () => null } });
	const last = [{ id: 'bad', label: 'Bad', shipments: [{ ref: 'B-1' }], failed: false }];
	assert.deepStrictEqual(await rgLoadShipments(reg, boot, last), [
		{ id: 'bad', label: 'Bad', shipments: [{ ref: 'B-1' }], failed: true },
		{ id: 'on', label: 'Consignment', shipments: [], failed: false },
	]);
	assert.deepStrictEqual((await rgLoadShipments(reg, boot))[0], { id: 'bad', label: 'Bad', shipments: [], failed: true });
});
