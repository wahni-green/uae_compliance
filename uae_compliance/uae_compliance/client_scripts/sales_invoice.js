const EINVOICE_STATUS_COLORS = {
	Cleared: "green",
	Delivered: "blue",
	Submitted: "blue",
	Generated: "blue",
	Pending: "orange",
	Invalid: "red",
	Rejected: "red",
	Failed: "red",
};

// Keep in step with CREDIT_REASONS in constants/pint_ae.py.
const CREDIT_NOTE_REASONS = {
	"DL8.61.1.A": __("The supply was cancelled"),
	"DL8.61.1.B": __("The tax treatment changed because the nature of the supply changed"),
	"DL8.61.1.C": __("The agreed consideration was altered (for example bad debt relief)"),
	"DL8.61.1.D": __("Goods or services were returned and the consideration returned"),
	"DL8.61.1.E": __("Tax was charged or the tax treatment applied in error"),
	VD: __("Volume discount"),
};

frappe.ui.form.on("Sales Invoice", {
	refresh(frm) {
		show_einvoice_status(frm);
		show_credit_note_reason_descriptions(frm);
		filter_original_invoice(frm);
	},
	customer(frm) {
		frm.set_value("uae_original_invoice", null);
	},
});

// Only a submitted invoice of this customer and company, dated on or before the credit note.
function filter_original_invoice(frm) {
	frm.set_query("uae_original_invoice", () => ({
		filters: {
			docstatus: 1,
			is_return: 0,
			customer: frm.doc.customer,
			company: frm.doc.company,
			posting_date: ["<=", frm.doc.posting_date],
		},
	}));
}

// The stored value stays the code; the dropdown also shows what the code means.
function show_credit_note_reason_descriptions(frm) {
	const options = [{ value: "", label: "" }].concat(
		Object.entries(CREDIT_NOTE_REASONS).map(([code, description]) => ({
			value: code,
			label: `${code} - ${description}`,
		}))
	);
	frm.set_df_property("uae_credit_note_reason_code", "options", options);
}

function show_einvoice_status(frm) {
	frm.dashboard.clear_headline();

	const status = frm.doc.uae_einvoice_status;
	if (frm.is_new() || !status) return;

	const color = EINVOICE_STATUS_COLORS[status] || "gray";
	frm.dashboard.set_headline_alert(
		`${__("E-Invoice Status")}: <strong>${__(status)}</strong>`,
		color
	);
}
