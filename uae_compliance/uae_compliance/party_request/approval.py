"""Applies a reviewed request to the customer, its primary address and its primary contact."""

import frappe
from frappe import _

from uae_compliance.uae_compliance.party_request.submission import DOCUMENT_FIELDS, split_emails


class RequestApproval:
	def __init__(self, request):
		self.request = request
		self.customer = frappe.get_doc("Customer", request.customer)

	def run(self) -> None:
		# The address and contact come first: the customer then links them in one save.
		self.customer.customer_primary_address = self.apply_address()
		self.customer.customer_primary_contact = self.apply_contact()
		self.apply_customer()
		self.customer.save()
		self.attach_documents()

	def apply_customer(self) -> None:
		request, customer = self.request, self.customer
		if request.update_customer_name and request.legal_name:
			customer.customer_name = request.legal_name

		customer.customer_type = request.customer_type
		customer.uae_trn = request.trn
		customer.uae_tin = request.tin
		customer.uae_legal_registration_type = request.legal_registration_type
		customer.uae_legal_registration_id = request.legal_registration_id
		# The customer form shows these two only for their registration type.
		is_licence = request.legal_registration_type == "Trade License"
		customer.uae_licence_authority = request.licence_authority if is_licence else None
		is_passport = request.legal_registration_type == "Passport"
		customer.uae_passport_country = request.passport_country if is_passport else None

	def apply_address(self) -> str:
		request = self.request
		name = self.customer.customer_primary_address
		address = frappe.get_doc("Address", name) if name else self.new_address()
		address.update(
			{
				"address_line1": request.address_line1,
				"city": request.city,
				"country": request.country,
				"uae_emirate": request.emirate,
				"pincode": request.pincode,
			}
		)
		address.save()
		return address.name

	def new_address(self):
		return frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": self.customer.name,
				"address_type": "Billing",
				"is_primary_address": 1,
				"links": [{"link_doctype": "Customer", "link_name": self.customer.name}],
			}
		)

	def apply_contact(self) -> str:
		request = self.request
		name = self.customer.customer_primary_contact
		contact = frappe.get_doc("Contact", name) if name else self.new_contact()
		contact.first_name = request.contact_person
		contact.last_name = None
		contact.set("email_ids", [])
		for index, email in enumerate(split_emails(request.email_ids)):
			contact.append("email_ids", {"email_id": email, "is_primary": 1 if index == 0 else 0})

		contact.set("phone_nos", [])
		if request.phone:
			contact.append("phone_nos", {"phone": request.phone, "is_primary_phone": 1})

		if request.mobile_no:
			contact.append("phone_nos", {"phone": request.mobile_no, "is_primary_mobile_no": 1})

		contact.save()
		return contact.name

	def new_contact(self):
		return frappe.get_doc(
			{
				"doctype": "Contact",
				"links": [{"link_doctype": "Customer", "link_name": self.customer.name}],
			}
		)

	def attach_documents(self) -> None:
		"""Files the documents on the customer too, so they stay with it after the request is closed."""
		for fieldname in DOCUMENT_FIELDS:
			url = self.request.get(fieldname)
			if url:
				frappe.get_doc(
					{
						"doctype": "File",
						"file_url": url,
						"is_private": 1,
						"attached_to_doctype": "Customer",
						"attached_to_name": self.customer.name,
					}
				).insert()
