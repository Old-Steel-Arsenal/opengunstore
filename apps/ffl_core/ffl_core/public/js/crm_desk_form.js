// A CRM lead, deal, task or note opened as a desk form (the bell, an assignment mail, the ToDo list,
// any desk link) goes to its conversation in CRM. ?desk=1 keeps the desk form.
(function () {
	const go = (frm) => {
		if (frm.is_new() || new URLSearchParams(window.location.search).has('desk')) return;
		frappe.xcall('ffl_core.assignment_notice.crm_url', { doctype: frm.doctype, name: frm.doc.name })
			.then((url) => { if (url) window.location.replace(url); });
	};
	['CRM Lead', 'CRM Deal', 'CRM Task', 'FCRM Note'].forEach((dt) => frappe.ui.form.on(dt, { onload: go }));
})();
