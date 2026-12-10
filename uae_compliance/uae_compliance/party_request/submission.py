"""What a customer may submit, and the checks on it. The public form and the reviewer's save share them."""

import re

import frappe
from frappe import _
from frappe.utils import validate_email_address

from uae_compliance.uae_compliance.utils.company import UAE
from uae_compliance.uae_compliance.utils.trn import validate_tin, validate_trn

OPEN_STATUSES = ("Sent", "Submitted")

# The form's text fields, in the order of the customer information form.
TEXT_FIELDS = (
	"customer_type",
	"legal_name",
	"digital_location_number",
	"address_line1",
	"city",
	"country",
	"emirate",
	"pincode",
	"contact_person",
	"phone",
	"mobile_no",
	"email_ids",
	"trn",
	"tin",
	"bank_account_no",
	"legal_registration_type",
	"legal_registration_id",
	"licence_authority",
	"passport_country",
)
CHECK_FIELDS = ("peppol_registered",)
DOCUMENT_FIELDS = ("trade_licence", "vat_certificate", "address_proof")

REQUIRED_FIELDS = {
	"customer_type": "Customer Type",
	"legal_name": "Customer Name as per Legal Documents",
	"address_line1": "Street Name",
	"city": "City",
	"country": "Country",
	"contact_person": "Contact Person",
	"email_ids": "Email",
	"legal_registration_type": "Legal Registration Type",
	"legal_registration_id": "Legal Registration ID",
}


def split_emails(value: str | None) -> list[str]:
	"""The form takes several emails separated by a semicolon; zen_it's Email Details are newline
	separated and sometimes repeat the same address, so this also dedupes."""
	emails = (email.strip() for email in re.split(r"[;,\n]", value or ""))
	return list(dict.fromkeys(email for email in emails if email))


class SubmissionValidator:
	"""Checks the values of a request and normalises TRN, TIN and emails in place."""

	def __init__(self, doc):
		self.doc = doc

	def run(self) -> None:
		self.check_required()
		self.check_conditional()
		self.check_emails()
		self.doc.trn = validate_trn(self.doc.trn, label=_("TRN"))
		self.doc.tin = validate_tin(self.doc.tin, label=_("TIN"))

	def check_required(self) -> None:
		for fieldname, label in REQUIRED_FIELDS.items():
			self.require(fieldname, label)

	def check_conditional(self) -> None:
		doc = self.doc
		if doc.country == UAE:
			self.require("emirate", "Emirate / State")

		if not (doc.phone or doc.mobile_no):
			frappe.throw(_("Enter a phone number or a mobile number."), title=_("Contact"))

		if doc.peppol_registered:
			self.require("tin", "TIN (Peppol ID)")

		if doc.legal_registration_type == "Trade License":
			self.require("licence_authority", "Issuing Authority")

		if doc.legal_registration_type == "Passport":
			self.require("passport_country", "Passport Issuing Country")

	def check_emails(self) -> None:
		emails = split_emails(self.doc.email_ids)
		for email in emails:
			if not validate_email_address(email):
				frappe.throw(_("{0} is not a valid email address.").format(frappe.bold(email)))

		self.doc.email_ids = "; ".join(emails)

	def require(self, fieldname: str, label: str) -> None:
		if not self.doc.get(fieldname):
			frappe.throw(_("{0} is required.").format(_(label)), title=_("Missing Information"))
