import frappe
from frappe.tests.utils import FrappeTestCase

from uae_compliance.tests import get_customer_group, get_uae_test_company


class TestTRNOnMasters(FrappeTestCase):
	def test_customer_trn_is_validated_and_normalized(self):
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"uae_buyer_category": "B2B",
				"uae_is_vat_registered": "Yes",
				"uae_is_peppol_registered": "No",
				"customer_name": "_Test UAE Customer",
				"customer_group": get_customer_group(),
				"uae_trn": "100-1234-5678-9003",
			}
		).insert()
		self.assertEqual(customer.uae_trn, "100123456789003")

		customer.uae_trn = "bad"
		self.assertRaises(frappe.ValidationError, customer.save)

	def test_supplier_tin_is_validated(self):
		supplier = frappe.get_doc({"doctype": "Supplier", "supplier_name": "_Test UAE Supplier"})
		supplier.uae_tin = "123"
		self.assertRaises(frappe.ValidationError, supplier.insert)

	def test_company_trn_is_validated(self):
		company = frappe.get_doc("Company", get_uae_test_company())
		company.uae_trn = "999"
		self.assertRaises(frappe.ValidationError, company.save)


class TestLegalRegistrationOnParties(FrappeTestCase):
	def customer(self, **kwargs):
		return frappe.get_doc(
			{
				"doctype": "Customer",
				"uae_buyer_category": "B2C",
				"customer_name": "_Test UAE Registration",
				"customer_group": get_customer_group(),
				**kwargs,
			}
		)

	def test_an_id_without_a_type_is_refused(self):
		customer = self.customer(uae_legal_registration_id="112345679000001")
		self.assertRaises(frappe.ValidationError, customer.insert)

	def test_a_trade_license_needs_its_authority(self):
		customer = self.customer(uae_legal_registration_type="Trade License")
		self.assertRaises(frappe.ValidationError, customer.insert)

		customer.uae_licence_authority = "Dubai Economy"
		customer.insert()

	def test_a_passport_needs_its_country(self):
		customer = self.customer(uae_legal_registration_type="Passport")
		self.assertRaises(frappe.ValidationError, customer.insert)

		customer.uae_passport_country = "India"
		customer.insert()

	def test_a_customer_without_a_registration_is_accepted(self):
		self.customer().insert()


class TestCustomerIdentifiers(FrappeTestCase):
	def customer(self, **kwargs):
		return frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "_Test UAE Identifiers",
				"customer_group": get_customer_group(),
				"uae_buyer_category": "B2B",
				"uae_is_vat_registered": "No",
				"uae_is_peppol_registered": "No",
				**kwargs,
			}
		)

	def trade_license(self):
		return {
			"uae_legal_registration_type": "Trade License",
			"uae_legal_registration_id": "112345679000001",
			"uae_licence_authority": "Dubai Economy",
		}

	def test_the_buyer_category_is_mandatory(self):
		self.assertRaises(frappe.MandatoryError, self.customer(uae_buyer_category="").insert)

	def test_a_consumer_needs_no_identifiers(self):
		self.customer(
			uae_buyer_category="B2C", uae_is_vat_registered="", uae_is_peppol_registered=""
		).insert()

	def test_a_business_must_answer_both_registration_questions(self):
		for fieldname in ("uae_is_vat_registered", "uae_is_peppol_registered"):
			customer = self.customer(uae_is_export_customer="Yes", **{fieldname: ""})
			self.assertRaises(frappe.ValidationError, customer.insert)

	def test_a_vat_registered_business_needs_its_trn(self):
		customer = self.customer(uae_is_vat_registered="Yes")
		self.assertRaises(frappe.ValidationError, customer.insert)

		customer.uae_trn = "100123456789003"
		customer.insert()

	def test_a_peppol_registered_business_needs_its_tin(self):
		customer = self.customer(uae_buyer_category="B2G", uae_is_peppol_registered="Yes")
		self.assertRaises(frappe.ValidationError, customer.insert)

		customer.uae_tin = "1234567890"
		customer.insert()

	def test_an_unregistered_business_must_say_whether_it_is_abroad(self):
		self.assertRaises(frappe.ValidationError, self.customer().insert)

	def test_an_unregistered_domestic_business_needs_a_legal_registration(self):
		customer = self.customer(uae_is_export_customer="No")
		self.assertRaises(frappe.ValidationError, customer.insert)

		customer.update(self.trade_license())
		customer.insert()

	def test_an_export_customer_needs_no_identifier(self):
		self.customer(uae_is_export_customer="Yes").insert()

	def test_a_registered_business_needs_no_legal_registration(self):
		customer = self.customer(
			uae_is_vat_registered="Yes", uae_trn="100123456789003", uae_is_export_customer="No"
		)
		customer.insert()
		self.assertFalse(customer.uae_is_export_customer)

	def test_a_business_changed_to_a_consumer_needs_no_identifiers(self):
		customer = self.customer(
			uae_is_vat_registered="Yes",
			uae_trn="100123456789003",
			uae_is_peppol_registered="Yes",
			uae_tin="1234567890",
		).insert()
		customer.uae_buyer_category = "B2C"
		customer.uae_trn = customer.uae_tin = ""
		customer.save()
