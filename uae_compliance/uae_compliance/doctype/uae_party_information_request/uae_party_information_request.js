frappe.ui.form.on("UAE Party Information Request", {
	refresh(frm) {
		if (frm.doc.status !== "Submitted") return;

		frm.add_custom_button(__("Approve"), () => {
			frappe.confirm(__("Update the customer, its address and its contact with these details?"), () =>
				frm.call("approve").then(() => frm.reload_doc())
			);
		}).addClass("btn-primary");

		frm.add_custom_button(__("Reject"), () => {
			frappe.prompt(
				{ fieldname: "reason", label: __("Reason"), fieldtype: "Small Text", reqd: 1 },
				({ reason }) => frm.call("reject", { reason }).then(() => frm.reload_doc()),
				__("Reject Request")
			);
		});
	},
});
