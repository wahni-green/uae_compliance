import inspect
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, now_datetime
from pypdf import PdfWriter

from uae_compliance.tests import get_customer_group
from uae_compliance.uae_compliance.party_request import public_form, sender
from uae_compliance.uae_compliance.party_request.sender import (
	DOCTYPE,
	SCOPE_ALL,
	SCOPE_MISSING,
	RequestSender,
	eligible_customers,
)

FORM = {
	"customer_type": "Company",
	"legal_name": "_Test PIR Legal Name",
	"address_line1": "Office 1, Street 2",
	"city": "Dubai",
	"country": "United Arab Emirates",
	"emirate": "Dubai",
	"contact_person": "Sara Ali",
	"mobile_no": "+971501234567",
	"email_ids": "a@example.com; b@example.com",
	"trn": "100123456789003",
	"tin": "1234567890",
	"peppol_registered": "1",
	"digital_location_number": "DLN-1",
	"legal_registration_type": "Trade License",
	"legal_registration_id": "TL-123",
	"licence_authority": "DED",
}


def make_pdf():
	writer = PdfWriter()
	writer.add_blank_page(width=100, height=100)
	buffer = BytesIO()
	writer.write(buffer)
	return buffer.getvalue()


PDF = make_pdf()


def make_customer(name="_Test PIR Customer", email="owner@example.com"):
	if not frappe.db.exists("Customer", name):
		frappe.get_doc(
			{"doctype": "Customer", "customer_name": name, "customer_group": get_customer_group()}
		).insert()

	if email and not frappe.db.get_value("Customer", name, "customer_primary_contact"):
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Owner",
				"email_ids": [{"email_id": email, "is_primary": 1}],
				"links": [{"link_doctype": "Customer", "link_name": name}],
			}
		).insert()
		frappe.db.set_value("Customer", name, "customer_primary_contact", contact.name)
		frappe.db.set_value("Customer", name, "email_id", email)

	return name


def make_request(customer, **values):
	token = "tok-" + frappe.generate_hash(length=10)
	doc = frappe.get_doc(
		{"doctype": DOCTYPE, "customer": customer, "token": token, "expires_on": add_days(now_datetime(), 5)}
	)
	doc.update(values)
	return doc.insert(), token


submit = inspect.unwrap(public_form.submit)


def fake_request(files):
	return SimpleNamespace(files=files, host="localhost", headers={})


def upload(name):
	return SimpleNamespace(filename=name, read=lambda size=-1: PDF)


class TestPartyRequest(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		# The daily job commits, so an earlier run can leave requests behind.
		frappe.db.delete(DOCTYPE)
		self.customer = make_customer()
		# The test site has no outgoing email account.
		self.sendmail = patch.object(frappe, "sendmail").start()
		self.addCleanup(patch.stopall)

	def tearDown(self):
		frappe.db.rollback()
		frappe.db.delete(DOCTYPE)

	def test_token_must_match_and_be_open(self):
		request, token = make_request(self.customer)
		self.assertEqual(public_form.get_open_request(request.name, token).name, request.name)
		for bad in ("wrong", "", None):
			self.assertRaises(frappe.PermissionError, public_form.get_open_request, request.name, bad)

		self.assertRaises(frappe.PermissionError, public_form.get_open_request, "UAE-PIR-99999", token)
		request.db_set("expires_on", add_days(now_datetime(), -1))
		self.assertRaises(frappe.PermissionError, public_form.get_open_request, request.name, token)

	def test_the_page_shows_the_form_for_a_good_link_and_one_message_for_a_bad_one(self):
		from frappe.website.serve import get_response

		request, token = make_request(self.customer)
		for link_token, expected in ((token, 'name="customer_type"'), ("bad", "invalid or has expired")):
			frappe.local.form_dict = frappe._dict({"request": request.name, "token": link_token})
			response = get_response("/party-info")
			self.assertEqual(response.status_code, 200)
			self.assertIn(expected, response.get_data(as_text=True))

	def test_send_emails_the_primary_contact_and_blocks_a_second_request(self):
		name = RequestSender().send(self.customer)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "recipient_email"), "owner@example.com")
		args = self.sendmail.call_args.kwargs
		self.assertEqual(args["recipients"], ["owner@example.com"])
		self.assertIn(f"/party-info?request={name}&token=", args["args"]["link"])
		self.assertRaises(frappe.ValidationError, RequestSender().send, self.customer)

	def test_send_needs_an_email(self):
		customer = make_customer("_Test PIR No Email", email=None)
		self.assertRaises(frappe.ValidationError, RequestSender().send, customer)

	def test_bulk_scope(self):
		self.assertIn(self.customer, eligible_customers(SCOPE_ALL))
		self.assertIn(self.customer, eligible_customers(SCOPE_MISSING))
		frappe.db.set_value(
			"Customer", self.customer, {"uae_trn": "100123456789003", "uae_tin": "1234567890"}
		)
		self.assertNotIn(self.customer, eligible_customers(SCOPE_MISSING))
		RequestSender().send(self.customer)
		self.assertNotIn(self.customer, eligible_customers(SCOPE_ALL))

	def test_daily_job_expires_links_and_reminds_once_due(self):
		request, _token = make_request(self.customer, recipient_email="owner@example.com")
		request.db_set(
			{"last_sent_on": add_days(now_datetime(), -8), "expires_on": add_days(now_datetime(), 3)}
		)
		sender.process_daily()
		request.reload()
		self.assertEqual((request.status, request.reminders_sent), ("Sent", 1))

		request.db_set("expires_on", add_days(now_datetime(), -1))
		sender.process_daily()
		self.assertEqual(frappe.db.get_value(DOCTYPE, request.name, "status"), "Expired")

	def test_submit_then_approve_updates_the_customer(self):
		request, token = make_request(self.customer, recipient_email="owner@example.com")
		frappe.local.form_dict = frappe._dict({"request": request.name, "token": token, **FORM})
		files = {
			"trade_licence": upload("tl.pdf"),
			"vat_certificate": upload("vat.pdf"),
			"address_proof": upload("proof.pdf"),
		}
		with patch.object(frappe.local, "request", fake_request(files), create=True):
			submit(request.name, token)

		request.reload()
		self.assertEqual(request.status, "Submitted")
		self.assertTrue(request.address_proof.startswith("/private/files/"))
		# The link works once.
		self.assertRaises(frappe.PermissionError, public_form.get_open_request, request.name, token)

		request.approve()
		customer = frappe.get_doc("Customer", self.customer)
		self.assertEqual((customer.uae_trn, customer.uae_tin), ("100123456789003", "1234567890"))
		self.assertEqual(customer.uae_licence_authority, "DED")
		self.assertEqual(
			frappe.db.get_value("Address", customer.customer_primary_address, "uae_emirate"), "Dubai"
		)
		emails = frappe.get_doc("Contact", customer.customer_primary_contact).email_ids
		self.assertEqual([row.email_id for row in emails], ["a@example.com", "b@example.com"])
		self.assertEqual(customer.customer_name, "_Test PIR Customer")  # the name change was not accepted
		self.assertEqual(
			frappe.db.count("File", {"attached_to_doctype": "Customer", "attached_to_name": customer.name}), 3
		)

	def assertRefused(self, request, token, files):
		with patch.object(frappe.local, "request", fake_request(files), create=True):
			self.assertRaises(frappe.ValidationError, submit, request.name, token)

	def test_invalid_values_and_files_are_refused(self):
		request, token = make_request(self.customer)
		frappe.local.form_dict = frappe._dict({"request": request.name, "token": token, **FORM, "tin": "12"})
		self.assertRefused(request, token, {})

		frappe.local.form_dict = frappe._dict({"request": request.name, "token": token, **FORM})
		bad = SimpleNamespace(filename="x.pdf", read=lambda size=-1: b"MZ not a pdf")
		self.assertRefused(request, token, {"trade_licence": bad})
		self.assertRefused(request, token, {"address_proof": upload("p.pdf")})  # the licence is missing
		self.assertEqual(frappe.db.get_value(DOCTYPE, request.name, "status"), "Sent")
