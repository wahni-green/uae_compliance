from unittest.mock import patch

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_field
from frappe.tests.utils import FrappeTestCase

from uae_compliance.tests import get_customer_group
from uae_compliance.uae_compliance.doctype.uae_bulk_information_request import (
	uae_bulk_information_request as bir,
)
from uae_compliance.uae_compliance.party_request import sender as sender_module
from uae_compliance.uae_compliance.party_request.sender import DOCTYPE, RequestSender

TERRITORY = "_Test BIR Territory"
OTHER_TERRITORY = "_Test BIR Other Territory"
TEMPLATE = "_Test BIR Template"


def ensure_email_details() -> None:
	"""The app assumes zen_it already has this customization: a child table of emails on Customer."""
	if not frappe.db.exists("DocType", "Email Details"):
		frappe.get_doc(
			{
				"doctype": "DocType",
				"name": "Email Details",
				"module": "Custom",
				"custom": 1,
				"istable": 1,
				"fields": [
					{"fieldname": "to", "fieldtype": "Small Text", "label": "To"},
					{"fieldname": "cc", "fieldtype": "Small Text", "label": "Cc"},
				],
				"permissions": [{"role": "System Manager"}],
			}
		).insert()

	if not frappe.db.exists("Custom Field", "Customer-email_details"):
		create_custom_field(
			"Customer",
			{
				"fieldname": "email_details",
				"fieldtype": "Table",
				"options": "Email Details",
				"label": "Email Details",
			},
		)


def ensure_territory() -> None:
	for territory in (TERRITORY, OTHER_TERRITORY):
		if not frappe.db.exists("Territory", territory):
			frappe.get_doc({"doctype": "Territory", "territory_name": territory, "is_group": 0}).insert()


def ensure_template() -> str:
	if not frappe.db.exists("Email Template", TEMPLATE):
		frappe.get_doc(
			{
				"doctype": "Email Template",
				"name": TEMPLATE,
				"subject": "Please update your information, {{ customer_name }}",
				"response": "Click here: {{ link }}",
			}
		).insert()
	return TEMPLATE


def make_customer(name, territory=None, emails=()):
	if frappe.db.exists("Customer", name):
		frappe.delete_doc("Customer", name, force=True, ignore_permissions=True)

	doc = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": name,
			"customer_group": get_customer_group(),
			"territory": territory or OTHER_TERRITORY,
		}
	)
	for to, cc in emails:
		doc.append("email_details", {"to": to, "cc": cc})
	return doc.insert()


def make_campaign(**values):
	return frappe.get_doc(
		{"doctype": "UAE Bulk Information Request", "email_template": ensure_template(), **values}
	).insert()


def daily_limit(limit):
	real = sender_module.get_setting
	return patch.object(
		sender_module, "get_setting", lambda name: limit if name == "info_request_daily_limit" else real(name)
	)


def no_queue():
	"""send_emails() enqueues run_campaign; the tests call it directly instead, so the real queue is skipped."""
	return patch.object(frappe, "enqueue", lambda *args, **kwargs: None)


class TestUAEBulkInformationRequest(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_email_details()
		ensure_territory()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE)
		frappe.db.delete("UAE Bulk Information Request")
		self.sendmail = patch.object(frappe, "sendmail").start()
		self.addCleanup(patch.stopall)

	def tearDown(self):
		frappe.db.rollback()
		frappe.db.delete(DOCTYPE)
		frappe.db.delete("UAE Bulk Information Request")

	def test_fetch_filters_by_territory_and_skips_customers_without_email(self):
		make_customer("_Test BIR A", territory=TERRITORY, emails=[("a@example.com", None)])
		make_customer("_Test BIR B", territory=OTHER_TERRITORY, emails=[("b@example.com", None)])
		make_customer("_Test BIR C", territory=TERRITORY, emails=[])

		doc = make_campaign(territory=TERRITORY)
		result = doc.fetch_customers()

		self.assertEqual(result, {"fetched": 1, "skipped_no_email": 1})
		doc.reload()
		self.assertEqual(doc.status, "Fetched")
		self.assertEqual([row.customer for row in doc.customers], ["_Test BIR A"])
		self.assertEqual(doc.customers[0].to_email, "a@example.com")

	def test_fetch_splits_and_dedupes_newline_separated_emails(self):
		# The "cc" on Email Details is zen_it's own and is not fetched: this campaign's Cc is a single
		# field on the request itself, set separately.
		make_customer("_Test BIR D", territory=TERRITORY, emails=[("x@example.com\nx@example.com", "y@example.com")])
		doc = make_campaign(territory=TERRITORY)
		doc.fetch_customers()
		doc.reload()
		self.assertEqual(doc.customers[0].to_email, "x@example.com")

	def test_fetch_excludes_a_customer_with_an_open_request(self):
		customer = make_customer("_Test BIR E", territory=TERRITORY, emails=[("e@example.com", None)])
		RequestSender().create(customer.name, ["e@example.com"], "tok")

		doc = make_campaign(territory=TERRITORY)
		result = doc.fetch_customers()
		self.assertEqual(result["fetched"], 0)

	def test_fetch_twice_is_refused(self):
		doc = make_campaign(territory=TERRITORY)
		doc.fetch_customers()
		self.assertRaises(frappe.ValidationError, doc.fetch_customers)

	def test_send_creates_a_request_and_mails_the_rendered_template(self):
		make_customer("_Test BIR F", territory=TERRITORY, emails=[("f@example.com", None)])
		doc = make_campaign(territory=TERRITORY, subject="Custom Subject", cc="g@example.com")
		doc.fetch_customers()
		doc.reload()
		with no_queue():
			doc.send_emails()
		bir.run_campaign(doc.name, "Administrator")

		doc.reload()
		self.assertEqual(doc.status, "Completed")
		self.assertEqual((doc.total_sent, doc.total_failed), (1, 0))
		self.assertEqual(doc.customers[0].status, "Sent")

		request_name = doc.customers[0].request
		self.assertTrue(frappe.db.exists(DOCTYPE, request_name))
		args = self.sendmail.call_args.kwargs
		self.assertEqual(args["recipients"], ["f@example.com"])
		self.assertEqual(args["cc"], ["g@example.com"])
		self.assertEqual(args["subject"], "Custom Subject")
		self.assertIn(f"/party-info?request={request_name}&token=", args["message"])

	def test_send_stops_at_the_daily_limit_and_can_be_resumed(self):
		for i in range(3):
			make_customer(f"_Test BIR Limit {i}", territory=TERRITORY, emails=[(f"limit{i}@example.com", None)])

		doc = make_campaign(territory=TERRITORY)
		doc.fetch_customers()
		doc.reload()
		with no_queue():
			doc.send_emails()

		with daily_limit(2):
			bir.run_campaign(doc.name, "Administrator")

		doc.reload()
		self.assertEqual(doc.status, "Sending")
		self.assertEqual(sum(1 for row in doc.customers if row.status == "Sent"), 2)
		self.assertEqual(sum(1 for row in doc.customers if row.status == "Pending"), 1)

		# No limit tomorrow: resuming finishes the rest.
		with no_queue():
			doc.send_emails()
		bir.run_campaign(doc.name, "Administrator")
		doc.reload()
		self.assertEqual(doc.status, "Completed")
		self.assertEqual(doc.total_sent, 3)
