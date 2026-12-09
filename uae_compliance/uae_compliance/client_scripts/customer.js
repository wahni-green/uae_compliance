frappe.ui.form.on("Customer", {
	refresh(frm) {
		if (frm.is_new()) return;

		frm.add_custom_button(
			__("Send Information Request"),
			() => {
				frappe
					.call({
						method: "uae_compliance.uae_compliance.party_request.sender.send_to_customer",
						args: { customer: frm.doc.name },
						freeze: true,
					})
					.then(() => frappe.show_alert({ message: __("The email has been sent."), indicator: "green" }));
			},
			__("Actions")
		);
	},
});
