// Several draft tickets paid one after another at the register (ffl.ticketQueue).
// A page sends the first in route option ffl_pos_invoice, the rest in ffl_pos_queue
// (a list, or comma-separated once it has been through the URL) and where to go when
// they are paid in ffl_return_route (a Desk page name). The register (ffl_core.bundle.js,
// takeRouteJob) opens the first; after each checkout the summary's New Order button
// opens the next, and after the last one goes back. Leaving the register drops the queue.
// A core without this opens the first ticket only, so a page can send the queue as is.
(function (root, factory) {
	var api = factory();
	if (typeof module === 'object' && module.exports) module.exports = api;
	else { root.ffl = root.ffl || {}; root.ffl.ticketQueue = api; }
})(typeof self !== 'undefined' ? self : this, function () {
	var MAX = 20;   // lazy: 20 tickets a queue, more than any party at a lane; raise when a page needs it

	function names(v) {
		var list = Array.isArray(v) ? v : (typeof v === 'string' ? v.split(',') : []);
		return list.map(function (s) { return String(s == null ? '' : s).trim(); }).filter(Boolean);
	}

	// The queue a route asks for, or null when it is one ticket and nowhere to go back to.
	function fromRoute(ro) {
		if (!ro || !ro.ffl_pos_invoice) return null;
		var tickets = [];
		[String(ro.ffl_pos_invoice).trim()].concat(names(ro.ffl_pos_queue)).forEach(function (n) {
			if (n && tickets.indexOf(n) < 0 && tickets.length < MAX) tickets.push(n);
		});
		// A page name only: the option came in on a URL.
		var back = /^[a-z0-9][a-z0-9-]*$/.test(String(ro.ffl_return_route || '')) ? String(ro.ffl_return_route) : null;
		if (tickets.length < 2 && !back) return null;
		return { tickets: tickets, at: 0, back: back };
	}

	// What New Order does once `submitted` is checked out: the next ticket, back, or nothing
	// (null: not the queue's ticket, the register goes on as usual).
	function after(q, submitted) {
		if (!q || q.tickets[q.at] !== submitted) return null;
		if (q.at + 1 < q.tickets.length) return { next: q.tickets[q.at + 1], n: q.at + 2, of: q.tickets.length };
		return q.back ? { back: q.back } : null;
	}

	return { fromRoute: fromRoute, after: after, MAX: MAX };
});
