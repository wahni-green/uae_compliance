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
			__("Record Purchase"),
			() => {
				const rows = selected().filter((r) => r.received && !r.invoice);
				if (rows.length !== 1) return frappe.msgprint(__("Select one Only Received row."));
				open_purchase_invoice_dialog(rows[0].received, refresh);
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

		// Link and Unlink match documents, Record Purchase makes one, Ignore and Restore Ignored
		// set documents aside. A line separates the groups.
		const menu = report.page.inner_toolbar.find(
			'.inner-group-button[data-label="Actions"] .dropdown-menu'
		);
		for (const label of [__("Record Purchase"), __("Ignore")]) {
			menu.find(`a[data-label="${encodeURIComponent(label)}"]`).before(
				'<div class="dropdown-divider"></div>'
			);
		}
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
		title: __("Record Purchase from {0}", [log]),
		size: "extra-large",
		fields: [
			{
				fieldname: "document_type",
				label: __("Create"),
				fieldtype: "Select",
				options: ["Purchase Invoice", "Purchase Receipt"],
				default: "Purchase Invoice",
				reqd: 1,
			},
			{
				fieldname: "purchase_order",
				label: __("Purchase Order"),
				fieldtype: "Link",
				options: "Purchase Order",
				onchange: () => load_order_items(dialog),
				get_query: () => ({
					filters: {
						company: defaults.company,
						supplier: dialog.get_value("supplier"),
						docstatus: 1,
						status: ["not in", ["Closed", "Completed", "Cancelled"]],
					},
				}),
			},
			{ fieldtype: "Column Break" },
			{
				fieldname: "supplier",
				label: __("Supplier"),
				fieldtype: "Link",
				options: "Supplier",
				default: defaults.supplier,
				reqd: 1,
				// The order is of the supplier, so another supplier leaves it behind.
				onchange: () => {
					const order = dialog.get_value("purchase_order");
					if (order) dialog.set_value("purchase_order", "");
				},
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
			{ fieldtype: "Section Break" },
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
				data: starting_rows(defaults),
				fields: [
					{
						fieldname: "einvoice_item",
						label: __("E-Invoice Item"),
						fieldtype: "Data",
						in_list_view: 1,
						read_only: 1,
						columns: 3,
					},
					{ fieldname: "po_row", fieldtype: "Data", hidden: 1 },
					{
						fieldname: "item_code",
						label: __("Item"),
						fieldtype: "Link",
						options: "Item",
						in_list_view: 1,
						reqd: 1,
						columns: 2,
						onchange: () => show_totals(dialog, defaults),
					},
					{
						fieldname: "qty",
						label: __("Qty"),
						fieldtype: "Float",
						in_list_view: 1,
						reqd: 1,
						default: 1,
						columns: 1,
						onchange: () => show_totals(dialog, defaults),
					},
					{
						fieldname: "rate",
						label: __("Rate"),
						fieldtype: "Float",
						in_list_view: 1,
						reqd: 1,
						columns: 1,
						onchange: () => show_totals(dialog, defaults),
					},
					{
						fieldname: "po_link",
						label: __("Purchase Order Row"),
						fieldtype: "Data",
						in_list_view: 1,
						read_only: 1,
						columns: 3,
					},
				],
			},
			{ fieldname: "totals", fieldtype: "HTML" },
			{
				fieldname: "order_section",
				fieldtype: "Section Break",
				label: __("Purchase Order Items"),
				depends_on: "purchase_order",
			},
			{
				fieldname: "link_help",
				fieldtype: "HTML",
				options: `<div class="text-muted small">${__(
					"Select rows in Items and the same number of rows below, then link them in order."
				)}</div>`,
			},
			{
				fieldname: "link_rows",
				label: __("Link Selected Rows"),
				fieldtype: "Button",
				click: () => link_selected_rows(dialog),
			},
			{
				fieldname: "unlink_rows",
				label: __("Unlink Selected Rows"),
				fieldtype: "Button",
				click: () => unlink_selected_rows(dialog),
			},
			{
				fieldname: "po_items",
				label: __("Purchase Order Items"),
				fieldtype: "Table",
				cannot_add_rows: true,
				cannot_delete_rows: true,
				data: [],
				fields: [
					{ fieldname: "po_row", fieldtype: "Data", hidden: 1 },
					{
						fieldname: "row_no",
						label: __("Row"),
						fieldtype: "Int",
						in_list_view: 1,
						read_only: 1,
						columns: 1,
					},
					{
						fieldname: "item_code",
						label: __("Item"),
						fieldtype: "Data",
						in_list_view: 1,
						read_only: 1,
						columns: 3,
					},
					{
						fieldname: "qty",
						label: __("Qty"),
						fieldtype: "Float",
						in_list_view: 1,
						read_only: 1,
						columns: 2,
					},
					{
						fieldname: "rate",
						label: __("Rate"),
						fieldtype: "Float",
						in_list_view: 1,
						read_only: 1,
						columns: 2,
					},
					{
						fieldname: "linked_to",
						label: __("Linked To"),
						fieldtype: "Data",
						in_list_view: 1,
						read_only: 1,
						columns: 2,
					},
				],
			},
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
						document_type: values.document_type,
						purchase_order: values.purchase_order,
					},
					callback: (r) => {
						dialog.hide();
						open_in_new_tab(r.message, values.document_type);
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

// One row for each line the e-invoice has, else one row for its whole amount.
function starting_rows(defaults) {
	if (!(defaults.lines || []).length) return [{ qty: 1, rate: defaults.taxable }];
	return defaults.lines.map((line) => ({
		einvoice_item: `${line.description} (${format_number(line.qty)} × ${format_number(
			line.rate
		)})`,
		qty: Math.abs(line.qty) || 1,
		rate: line.rate,
	}));
}

function load_order_items(dialog) {
	const order = dialog.get_value("purchase_order") || "";
	// The field also reports a change that is none, which must not undo the links.
	if (order === (dialog.loaded_order || "")) return;

	dialog.loaded_order = order;
	// A new order invalidates the links to the old one, and its rows are not the new one's.
	const items = dialog.get_value("items") || [];
	set_rows(
		dialog,
		"items",
		items.map((r) => ({ ...r, po_row: "", po_link: "" }))
	);
	set_rows(dialog, "po_items", []);
	if (!order) return;

	frappe.call({
		method: "frappe.client.get",
		args: { doctype: "Purchase Order", name: order },
		callback: (r) => {
			// A slower answer for an order that is no longer chosen is dropped.
			if (!r || !r.message || dialog.loaded_order !== order) return;

			set_rows(
				dialog,
				"po_items",
				r.message.items.map((line) => ({
					po_row: line.name,
					row_no: line.idx,
					item_code: line.item_code,
					qty: line.qty,
					rate: line.rate,
					linked_to: "",
				}))
			);
		},
	});
}

function set_rows(dialog, fieldname, rows) {
	const field = dialog.fields_dict[fieldname];
	field.df.data = rows;
	field.grid.df.data = rows;
	field.grid.refresh();
}

function selected_names(dialog, fieldname) {
	return new Set(dialog.fields_dict[fieldname].grid.get_selected_children().map((r) => r.name));
}

function link_selected_rows(dialog) {
	const items = dialog.get_value("items") || [];
	const order_rows = dialog.get_value("po_items") || [];
	const chosen = selected_names(dialog, "items");
	const chosen_po = selected_names(dialog, "po_items");
	const from = items.filter((r) => chosen.has(r.name));
	const to = order_rows.filter((r) => chosen_po.has(r.name));
	if (!from.length || from.length !== to.length) {
		return frappe.msgprint(__("Select the same number of rows in both tables."));
	}

	const clash = from.find((row, i) => row.item_code && row.item_code !== to[i].item_code);
	if (clash) {
		return frappe.msgprint(
			__("{0} cannot be linked to a row of {1}.", [
				clash.item_code,
				to[from.indexOf(clash)].item_code,
			])
		);
	}

	from.forEach((row, i) => {
		// A row of the order is linked to one row only.
		items.forEach((other) => {
			if (other.po_row === to[i].po_row) Object.assign(other, { po_row: "", po_link: "" });
		});
		Object.assign(row, {
			item_code: to[i].item_code,
			po_row: to[i].po_row,
			po_link: `${to[i].row_no}: ${to[i].item_code}`,
		});
	});
	refresh_links(dialog, items);
}

function unlink_selected_rows(dialog) {
	const chosen = selected_names(dialog, "items");
	const items = dialog.get_value("items") || [];
	items
		.filter((r) => chosen.has(r.name))
		.forEach((r) => Object.assign(r, { po_row: "", po_link: "" }));
	refresh_links(dialog, items);
}

function refresh_links(dialog, items) {
	const row_numbers = Object.fromEntries(
		items.filter((r) => r.po_row).map((r) => [r.po_row, r.idx])
	);
	set_rows(dialog, "items", items);
	set_rows(
		dialog,
		"po_items",
		(dialog.get_value("po_items") || []).map((r) => ({
			...r,
			linked_to: row_numbers[r.po_row] ? __("Item row {0}", [row_numbers[r.po_row]]) : "",
		}))
	);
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

function open_in_new_tab(name, document_type) {
	const route = frappe.router.slug(document_type);
	const url = frappe.urllib.get_full_url(`/app/${route}/${encodeURIComponent(name)}`);
	// Browsers may block a tab opened after a server call; then the link is shown instead.
	if (!window.open(url, "_blank")) {
		frappe.msgprint(`<a href="${url}" target="_blank">${name}</a>`, __("Draft Created"));
	}
}
