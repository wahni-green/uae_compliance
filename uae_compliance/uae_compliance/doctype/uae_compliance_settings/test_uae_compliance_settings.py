import json

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils.password import set_encrypted_password

from uae_compliance.tests import get_uae_test_company
from uae_compliance.uae_compliance.einvoice import registry
from uae_compliance.uae_compliance.einvoice.asp_client import (
	ASPClient,
	StatusResult,
	SubmitResult,
)


class TestUAEComplianceSettings(FrappeTestCase):
	def setUp(self):
		self.settings = frappe.get_doc("UAE Compliance Settings")

	def test_defaults(self):
		self.assertEqual(self.settings.settings_currency, "AED")
		self.assertEqual(self.settings.simplified_tax_invoice_threshold, 10000)
		self.assertEqual(self.settings.mandatory_registration_threshold, 375000)
		self.assertEqual(self.settings.voluntary_registration_threshold, 187500)

	def test_rejects_duplicate_company_rows(self):
		company = get_uae_test_company()
		account = frappe.db.get_value("Account", {"company": company, "is_group": 0}, "name")
		self.settings.vat_accounts = []
		for _ in range(2):
			self.settings.append("vat_accounts", {"company": company, "output_vat_account": account})

		self.assertRaises(frappe.ValidationError, self.settings.validate)

	def test_rejects_invalid_regex(self):
		self.settings.vat_accounts = []
		self.settings.trn_pattern = "([unclosed"
		self.assertRaises(frappe.ValidationError, self.settings.validate)

	def test_rejects_account_of_another_company(self):
		company = get_uae_test_company()
		other = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": "_Test Other VAT Co",
				"abbr": "TOV",
				"default_currency": "AED",
				"country": "United Arab Emirates",
			}
		).insert()
		foreign = frappe.db.get_value("Account", {"company": other.name, "is_group": 0}, "name")
		self.settings.vat_accounts = []
		self.settings.append("vat_accounts", {"company": company, "output_vat_account": foreign})

		self.assertRaises(frappe.ValidationError, self.settings.validate)

	def test_rejects_group_account(self):
		company = get_uae_test_company()
		group = frappe.db.get_value("Account", {"company": company, "is_group": 1}, "name")
		self.settings.vat_accounts = []
		self.settings.append("vat_accounts", {"company": company, "output_vat_account": group})

		self.assertRaises(frappe.ValidationError, self.settings.validate)

	def test_rejects_same_input_and_output_account(self):
		company = get_uae_test_company()
		account = frappe.db.get_value("Account", {"company": company, "is_group": 0}, "name")
		self.settings.vat_accounts = []
		self.settings.append(
			"vat_accounts",
			{"company": company, "output_vat_account": account, "input_vat_account": account},
		)

		self.assertRaises(frappe.ValidationError, self.settings.validate)

	def test_rejects_same_excise_and_vat_account(self):
		company = get_uae_test_company()
		account = frappe.db.get_value("Account", {"company": company, "is_group": 0}, "name")
		for fieldname in ("output_vat_account", "input_vat_account"):
			self.settings.vat_accounts = []
			self.settings.append(
				"vat_accounts", {"company": company, fieldname: account, "excise_tax_account": account}
			)

			self.assertRaises(frappe.ValidationError, self.settings.validate)


class DemoASP(ASPClient):
	name = "Demo"
	required_settings = ("endpoint_url", "client_id", "client_secret")

	def submit(self, document, idempotency_key):
		return SubmitResult("DEMO-1", "Submitted")

	def get_status(self, provider_reference):
		return StatusResult("Cleared")


class TestUAEEInvoiceCompanies(FrappeTestCase):
	def setUp(self):
		self.company = get_uae_test_company()
		self.settings = self._fresh()

	def register_demo(self):
		"""Make the Demo provider selectable for the length of a test."""
		registry.register_provider(DemoASP)
		self.addCleanup(registry._PROVIDERS.pop, "Demo", None)

		field = frappe.get_meta("UAE E-Invoice Company Setting").get_field("provider")
		options = field.options
		field.options = f"{options}\nDemo"
		self.addCleanup(setattr, field, "options", options)

	def _fresh(self):
		settings = frappe.get_doc("UAE Compliance Settings")
		settings.companies = []
		return settings

	def _row(self, **values):
		self.settings.append(
			"companies",
			{"company": self.company, "enabled": 1, "provider": "Mock", "environment": "Sandbox", **values},
		)

	def test_the_mock_provider_is_always_available(self):
		self.assertIn("Mock", registry.get_provider_names())

	def test_every_provider_can_be_selected(self):
		options = frappe.get_meta("UAE E-Invoice Company Setting").get_field("provider").options
		self.assertEqual(options.split("\n"), registry.get_provider_names())

	def test_valid_settings_save(self):
		self._row()
		self.settings.save()

	def test_an_unknown_provider_is_refused(self):
		self._row(provider="Nobody")
		self.assertRaises(frappe.ValidationError, self.settings.save)

	def test_a_company_can_only_appear_once(self):
		self._row()
		self._row()
		self.assertRaises(frappe.ValidationError, self.settings.save)

	def test_extra_configuration_must_be_a_json_object(self):
		self._row(extra_config="{not json")
		self.assertRaises(frappe.ValidationError, self.settings.save)

		self.settings = self._fresh()
		self._row(extra_config="[1, 2]")
		self.assertRaises(frappe.ValidationError, self.settings.save)

	def test_a_provider_can_require_settings(self):
		self.register_demo()

		self._row(provider="Demo")
		self.assertRaises(frappe.ValidationError, self.settings.save)

		self.settings = self._fresh()
		self._row(provider="Demo", endpoint_url="https://asp.example", client_id="id", client_secret="secret")
		self.settings.save()

	def test_a_disabled_row_needs_nothing(self):
		self.register_demo()

		self._row(provider="Demo", enabled=0)
		self.settings.save()

	def test_the_client_is_built_from_the_row_and_the_stored_secret(self):
		self.register_demo()

		self._row(
			provider="Demo",
			endpoint_url="https://asp.example",
			client_id="id",
			client_secret="s3cret",
			extra_config=json.dumps({"region": "ae"}),
		)
		self.settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")

		client = registry.get_client(self.company)

		self.assertIsInstance(client, DemoASP)
		self.assertEqual(client.config.endpoint_url, "https://asp.example")
		self.assertEqual(client.config.client_secret, "s3cret")
		self.assertEqual(client.config.extra, {"region": "ae"})

	def test_no_client_for_a_company_that_is_not_enabled(self):
		self.settings.save()
		frappe.clear_document_cache("UAE Compliance Settings", "UAE Compliance Settings")
		self.assertRaises(frappe.ValidationError, registry.get_client, self.company)

	def _omega_row(self, base_url="https://site.example"):
		self._row(
			provider="Omega One",
			endpoint_url="https://omega.example/api/v1",
			client_secret="mzk_secret",
			extra_config=json.dumps({"webhook_base_url": base_url}),
		)
		self.settings.save()
		return self.settings.companies[0]

	def test_a_row_without_a_webhook_secret_awaits_registration(self):
		row = self._omega_row()
		self.assertEqual(self.settings.get_rows_awaiting_webhook(), [row])

	def test_a_row_with_a_webhook_secret_is_left_alone(self):
		row = self._omega_row()
		set_encrypted_password(row.doctype, row.name, "whsec_kept", "webhook_secret")
		self.assertEqual(self.settings.get_rows_awaiting_webhook(), [])

	def test_a_site_without_public_https_stays_on_polling(self):
		self._omega_row(base_url="http://localhost:8000")
		self.assertEqual(self.settings.get_rows_awaiting_webhook(), [])

	def test_a_provider_without_webhooks_awaits_nothing(self):
		self._row()
		self.settings.save()
		self.assertEqual(self.settings.get_rows_awaiting_webhook(), [])


class TestRegistrationCheckTrigger(FrappeTestCase):
	"""Which rows of the settings are asked about their registration when the settings are saved."""

	def row(self, **values):
		return frappe._dict(
			{
				"name": "r1",
				"company": "C",
				"provider": "KGRN",
				"environment": "Sandbox",
				"endpoint_url": "https://uat",
				"enabled": 1,
				**values,
			}
		)

	def changed(self, row, saved, typed=()):
		settings = frappe.new_doc("UAE Compliance Settings")
		settings._typed_secrets = set(typed)
		before = frappe._dict(companies=[saved] if saved else [])
		settings.get_doc_before_save = lambda: before
		return settings._connection_changed(row)

	def test_a_row_left_as_it_was_is_not_checked(self):
		self.assertFalse(self.changed(self.row(extra_config="{}"), self.row()))

	def test_a_new_or_switched_on_row_is_checked(self):
		self.assertTrue(self.changed(self.row(), None))
		self.assertTrue(self.changed(self.row(), self.row(enabled=0)))

	def test_a_changed_address_or_token_is_checked(self):
		self.assertTrue(self.changed(self.row(endpoint_url="https://live"), self.row()))
		self.assertTrue(self.changed(self.row(), self.row(), typed={"r1"}))
