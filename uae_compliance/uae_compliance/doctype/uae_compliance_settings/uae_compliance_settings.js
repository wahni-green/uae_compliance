// What each provider reads from the Extra Configuration, with placeholder values to replace. Keys that
// would change behaviour when left as a sample (the ClearTax trn and branch) are left out.
const EXTRA_CONFIG_TEMPLATES = {
	ClearTax: { timeout: 60, inbound_days: 30 },
	Microvista: { client_code: "CLIENT_CODE", version: "v1", timeout: 60, inbound_days: 30 },
	KGRN: { timeout: 60 },
	"Omega One": { timeout: 60, inbound_days: 30 },
	Tronstride: { timeout: 60, inbound_days: 30 },
	Mock: { behavior: "clear" },
};

// The module of each provider that takes webhooks: its receiver and, where it has one, its registration.
const WEBHOOK_MODULES = {
	"Omega One": "uae_compliance.uae_compliance.einvoice.asp_clients.omega_one_webhook",
	KGRN: "uae_compliance.uae_compliance.einvoice.asp_clients.kgrn_webhook",
	Tronstride: "uae_compliance.uae_compliance.einvoice.asp_clients.tronstride_webhook",
};

let registeringWebhook = false;

frappe.ui.form.on("UAE Compliance Settings", {
	setup(frm) {
		["output_vat_account", "input_vat_account", "excise_tax_account"].forEach((fieldname) => {
			frm.set_query(fieldname, "vat_accounts", (doc, cdt, cdn) => {
				const row = locals[cdt][cdn];
				return { filters: { company: row.company, is_group: 0 } };
			});
		});
	},
});

frappe.ui.form.on("UAE E-Invoice Company Setting", {
	form_render(frm, cdt, cdn) {
		// Where the provider is to call: this site, or the `webhook_base_url` of the Extra Configuration.
		const row = locals[cdt][cdn];
		const webhookModule = WEBHOOK_MODULES[row.provider];
		if (!webhookModule) return;
		let extra = {};
		try {
			extra = JSON.parse(row.extra_config || "{}");
		} catch (e) {
			// Unreadable Extra Configuration: show the site's own address.
		}
		const base = (extra.webhook_base_url || frappe.urllib.get_base_url()).replace(/\/+$/, "");
		row.webhook_url = `${base}/api/method/${webhookModule}.receive?setting=${cdn}`;
		frm.fields_dict.companies.grid.refresh();
	},

	register_webhook(frm, cdt, cdn) {
		// The call can take a while (Omega makes a test call to this site), and a second click
		// would register the webhook again with a new secret.
		if (registeringWebhook) return;
		registeringWebhook = true;

		frappe
			.call({
				method: `${WEBHOOK_MODULES[locals[cdt][cdn].provider]}.register_webhook`,
				args: { setting: cdn },
				freeze: true,
				freeze_message: __("Registering the webhook..."),
			})
			.then((r) => frappe.msgprint(r.message))
			.finally(() => {
				registeringWebhook = false;
			});
	},

	provider(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		const template = EXTRA_CONFIG_TEMPLATES[row.provider];

		// Never overwrite what has already been typed in.
		if (template && !row.extra_config) {
			frappe.model.set_value(cdt, cdn, "extra_config", JSON.stringify(template, null, 2));
		}
	},
});
