frappe.query_reports["UAE Purchase Reconciliation"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.add_months(frappe.datetime.get_today(), -1),
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: ["", "Matched", "Mismatch", "Only Received", "Only in Books", "Ignored"],
		},
	],

	get_datatable_options(options) {
		return Object.assign(options, { checkboxColumn: true });
	},

	onload(report) {
		const call = (method, args, done) =>
			frappe.call({
				method: `uae_compliance.uae_compliance.einvoice.reconciliation.${method}`,
				args,
				callback: done,
			});

		const selected = () =>
			report.datatable.rowmanager
				.getCheckedRows()
				.map((i) => report.data[i])
				.filter(Boolean);

		const refresh = () => report.refresh();

		report.page.add_inner_button(__("Run Matching"), () => {
			const filters = report.get_values();
			call(
				"run_matching",
				{
					company: filters.company,
					from_date: filters.from_date,
					to_date: filters.to_date,
				},
				(r) => {
					frappe.show_alert({
						message: __("{0} matched", [r.message.matched]),
						indicator: "green",
					});
					refresh();
				}
			);
		});

		report.page.add_inner_button(
			__("Link"),
			() => {
				const rows = selected();
				let log, invoice;
				if (rows.length === 1 && rows[0].received && rows[0].invoice) {
					({ received: log, invoice } = rows[0]);
				} else if (rows.length === 2) {
					log = (rows.find((r) => r.received && !r.invoice) || {}).received;
					invoice = (rows.find((r) => r.invoice && !r.received) || {}).invoice;
				}

				if (!log || !invoice) {
					frappe.msgprint(
						__(
							"Select one Mismatch row, or one Only Received row and one Only in Books row."
						)
					);
					return;
				}

				call("link_documents", { log, invoice }, refresh);
			},
			__("Actions")
		);

		report.page.add_inner_button(
			__("Create Purchase Invoice"),
			() => {
				const rows = selected().filter((r) => r.received && !r.invoice);
				if (rows.length !== 1) return frappe.msgprint(__("Select one Only Received row."));
				open_purchase_invoice_dialog(rows[0].received, refresh);
			},
			__("Actions")
		);

		report.page.add_inner_button(
			__("Unlink"),
			() => {
				const logs = selected()
					.filter((r) => r.received && r.invoice)
					.map((r) => r.received);
				if (!logs.length) return frappe.msgprint(__("Select linked rows."));
				call("unlink_documents", { logs }, refresh);
			},
			__("Actions")
		);

		report.page.add_inner_button(
			__("Ignore"),
			() => {
				const rows = selected();
				const logs = rows.filter((r) => r.received && !r.invoice).map((r) => r.received);
				const invoices = rows
					.filter((r) => r.invoice && !r.received)
					.map((r) => r.invoice);
				if (!logs.length && !invoices.length)
					return frappe.msgprint(__("Select Only Received or Only in Books rows."));
				call("ignore_documents", { logs, invoices }, refresh);
			},
			__("Actions")
		);

		report.page.add_inner_button(
			__("Restore Ignored"),
			() => {
				const rows = selected();
				const logs = rows.filter((r) => r.received && !r.invoice).map((r) => r.received);
				const invoices = rows
					.filter((r) => r.invoice && !r.received)
					.map((r) => r.invoice);
				if (!logs.length && !invoices.length)
					return frappe.msgprint(__("Select ignored rows."));
				call("restore_documents", { logs, invoices }, refresh);
			},
			__("Actions")
		);
	},
};

const DRAFT_API = "uae_compliance.uae_compliance.einvoice.purchase_draft";
// The taxable amount and the VAT together may differ by this much (as in the matching).
const TOLERANCE = 1;

function open_purchase_invoice_dialog(log, done) {
	frappe.call({
		method: `${DRAFT_API}.get_draft_defaults`,
		args: { log },
		callback: (r) => show_dialog(log, r.message, done),
	});
}

function show_dialog(log, defaults, done) {
	const dialog = new frappe.ui.Dialog({
		title: __("Create Purchase Invoice from {0}", [log]),
		size: "large",
		fields: [
			{
				fieldname: "supplier",
				label: __("Supplier"),
				fieldtype: "Link",
				options: "Supplier",
				default: defaults.supplier,
				reqd: 1,
			},
			{
				fieldname: "sender",
				label: __("Sent by"),
				fieldtype: "Data",
				default: defaults.party_name,
				read_only: 1,
			},
			{
				fieldname: "taxes_and_charges",
				label: __("Purchase Taxes and Charges Template"),
				fieldtype: "Link",
				options: "Purchase Taxes and Charges Template",
				default: defaults.taxes_and_charges,
				get_query: () => ({ filters: { company: defaults.company, disabled: 0 } }),
			},
			{ fieldtype: "Column Break" },
			{
				fieldname: "bill_no",
				label: __("Bill No"),
				fieldtype: "Data",
				default: defaults.bill_no,
				read_only: 1,
			},
			{
				fieldname: "bill_date",
				label: __("Bill Date"),
				fieldtype: "Date",
				default: defaults.bill_date,
				read_only: 1,
			},
			{
				fieldname: "currency",
				label: __("Currency"),
				fieldtype: "Data",
				default: defaults.currency,
				read_only: 1,
			},
			{ fieldtype: "Section Break" },
			{
				fieldname: "items",
				label: __("Items"),
				fieldtype: "Table",
				reqd: 1,
				cannot_add_rows: false,
				data: [{ qty: 1, rate: defaults.taxable }],
				fields: [
					{
						fieldname: "item_code",
						label: __("Item"),
						fieldtype: "Link",
						options: "Item",
						in_list_view: 1,
						reqd: 1,
						columns: 4,
						onchange: () => show_totals(dialog, defaults),
					},
					{
						fieldname: "qty",
						label: __("Qty"),
						fieldtype: "Float",
						in_list_view: 1,
						reqd: 1,
						default: 1,
						columns: 2,
						onchange: () => show_totals(dialog, defaults),
					},
					{
						fieldname: "rate",
						label: __("Rate"),
						fieldtype: "Float",
						in_list_view: 1,
						reqd: 1,
						columns: 2,
						onchange: () => show_totals(dialog, defaults),
					},
				],
			},
			{ fieldname: "totals", fieldtype: "HTML" },
		],
		primary_action_label: __("Create Draft"),
		primary_action: (values) => {
			const create = () =>
				frappe.call({
					method: `${DRAFT_API}.create_purchase_invoice`,
					args: {
						log,
						supplier: values.supplier,
						items: values.items,
						taxes_and_charges: values.taxes_and_charges,
					},
					callback: (r) => {
						dialog.hide();
						open_in_new_tab(r.message);
						done();
					},
				});

			if (items_differ(values.items, defaults)) {
				frappe.confirm(
					__(
						"The items do not add up to the taxable amount of the e-invoice. Create it anyway?"
					),
					create
				);
			} else {
				create();
			}
		},
	});

	dialog.show();
	show_totals(dialog, defaults);
}

function items_total(items) {
	return (items || []).reduce((sum, row) => sum + flt(row.qty) * flt(row.rate), 0);
}

function items_differ(items, defaults) {
	return Math.abs(items_total(items) - flt(defaults.taxable)) > TOLERANCE;
}

function show_totals(dialog, defaults) {
	const items = dialog.get_value("items");
	const differs = items_differ(items, defaults);
	const money = (value) => format_currency(value, defaults.currency);
	dialog.get_field("totals").$wrapper.html(`
		<div class="text-${differs ? "danger" : "success"}">
			${__("Items total")}: ${money(items_total(items))} &middot;
			${__("E-Invoice taxable amount")}: ${money(defaults.taxable)} &middot;
			${__("E-Invoice VAT")}: ${money(defaults.tax)}
		</div>
		<div class="text-muted small">
			${__("The draft is linked to the e-invoice when you submit it.")}
		</div>`);
}

function open_in_new_tab(name) {
	const url = frappe.urllib.get_full_url(`/app/purchase-invoice/${encodeURIComponent(name)}`);
	// Browsers may block a tab opened after a server call; then the link is shown instead.
	if (!window.open(url, "_blank")) {
		frappe.msgprint(
			`<a href="${url}" target="_blank">${name}</a>`,
			__("Draft Purchase Invoice Created")
		);
	}
}
