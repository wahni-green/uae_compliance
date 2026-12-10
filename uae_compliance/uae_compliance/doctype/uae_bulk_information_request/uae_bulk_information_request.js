frappe.ui.form.on("UAE Bulk Information Request", {
	refresh(frm) {
		frm.set_query("sender", () => ({ filters: { enable_outgoing: 1 } }));

		if (["Draft", "Fetched"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Fetch Customers"), async () => {
				if (frm.is_dirty()) {
					await frm.save();
				}
				const { message } = await frm.call("fetch_customers");
				const lines = [
					__("Fetched {0} customers.", [message.fetched]),
					__("{0} skipped for want of an email.", [message.skipped_no_email]),
				];
				if (message.already_open) {
					lines.push(
						__("{0} of them already have an open information request and will be skipped when sending.", [
							message.already_open,
						])
					);
				}
				frappe.msgprint({
					title: __("Fetch Customers"),
					message: lines.join("<br>"),
					indicator: message.already_open ? "orange" : "blue",
				});
				frm.reload_doc();
			});
		}

		const pendingCount = (frm.doc.customers || []).filter((row) => row.status === "Pending").length;
		if (["Fetched", "Sending"].includes(frm.doc.status) && pendingCount) {
			frm.add_custom_button(__("Send Emails"), () => {
				frappe.confirm(
					__("Send the information request email to {0} customers?", [pendingCount]),
					async () => {
						if (frm.is_dirty()) {
							await frm.save();
						}
						await frm.call("send_emails");
						frappe.show_alert({ message: __("The emails are being sent."), indicator: "green" });
						frm.reload_doc();
					}
				);
			}).addClass("btn-primary");
		}
	},
});
