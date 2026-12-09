// The Gun Shop sidebar's Marketing › Templates link is for whoever may change a template (a manager);
// marketing staff choose a template on a campaign and never need the list. Hidden, not refused: the
// DocType's own permissions are the gate (staff read templates, they do not write them).
(function () {
	'use strict';

	var MANAGER_ROLES = ['Sales Manager', 'System Manager'];

	function hide() {
		if (!frappe.user || !frappe.user.has_role) return;
		if (MANAGER_ROLES.some(function (role) { return frappe.user.has_role(role); })) return;
		if (document.getElementById('mkt-nav-style')) return;
		var style = document.createElement('style');
		style.id = 'mkt-nav-style';
		style.textContent = '.standard-sidebar-item:has(> a.item-anchor[href$="/marketing-template"]){display:none}';
		document.head.appendChild(style);
	}

	$(document).on('startup', hide);
	if (frappe.boot && frappe.boot.user) hide();
})();
