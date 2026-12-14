"""The guest side of the information form: the magic link check, the pre-filled values and the submit."""

import hmac

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import get_datetime, now_datetime

from uae_compliance.uae_compliance.party_request.sender import DOCTYPE
from uae_compliance.uae_compliance.party_request.submission import CHECK_FIELDS, TEXT_FIELDS
from uae_compliance.uae_compliance.party_request.uploads import UploadSaver

# One message for every reason, so a guest learns nothing about which requests exist.
INVALID_LINK = "This link is invalid or has expired. Please ask for a new one."


def get_open_request(request: str | None, token: str | None):
	"""The request a magic link points to. Throws when the token is wrong, used or expired."""
	doc = frappe.get_doc(DOCTYPE, request) if request and frappe.db.exists(DOCTYPE, request) else None
	stored = doc.get_password("token", raise_exception=False) if doc else None
	valid = (
		doc
		and stored
		and hmac.compare_digest(stored.encode(), (token or "").encode())
		and doc.status == "Sent"
		and get_datetime(doc.expires_on) > now_datetime()
	)
	if not valid:
		frappe.throw(_(INVALID_LINK), frappe.PermissionError)

	return doc


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60)
def submit(request: str, token: str) -> None:
	doc = get_open_request(request, token)
	form = frappe.form_dict
	for fieldname in TEXT_FIELDS:
		doc.set(fieldname, (form.get(fieldname) or "").strip())

	for fieldname in CHECK_FIELDS:
		doc.set(fieldname, 1 if form.get(fieldname) in ("1", "on", "true") else 0)

	doc.validate_submission()
	for fieldname, url in UploadSaver(doc, frappe.request.files).save_all().items():
		doc.set(fieldname, url)

	doc.status = "Submitted"
	doc.submitted_on = now_datetime()
	doc.require_documents()
	doc.flags.ignore_permissions = True
	doc.save()


class FormValues:
	"""What the form starts with: the customer's current master data."""

	def __init__(self, customer: str):
		self.customer = frappe.get_doc("Customer", customer)

	def get(self) -> dict:
		values = {
			"legal_name": self.customer.customer_name,
			"customer_type": self.customer.customer_type,
			"trn": self.customer.uae_trn,
			"tin": self.customer.uae_tin,
			"peppol_registered": 1 if self.customer.uae_tin else 0,
			"legal_registration_type": self.customer.uae_legal_registration_type,
			"legal_registration_id": self.customer.uae_legal_registration_id,
			"licence_authority": self.customer.uae_licence_authority,
			"passport_country": self.customer.uae_passport_country,
		}
		values.update(self.address_values())
		values.update(self.contact_values())
		return {key: value for key, value in values.items() if value}

	def address_values(self) -> dict:
		name = self.customer.customer_primary_address
		if not name:
			return {}

		address = frappe.db.get_value(
			"Address",
			name,
			["address_line1", "city", "country", "uae_emirate", "pincode"],
			as_dict=True,
		)
		address["emirate"] = address.pop("uae_emirate")
		return address

	def contact_values(self) -> dict:
		name = self.customer.customer_primary_contact
		if not name:
			return {}

		contact = frappe.get_doc("Contact", name)
		return {
			"contact_person": contact.full_name,
			"phone": contact.phone,
			"mobile_no": contact.mobile_no,
			"email_ids": "; ".join(row.email_id for row in contact.email_ids),
		}
