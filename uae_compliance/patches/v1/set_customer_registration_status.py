import frappe
from frappe.query_builder import Case
from frappe.query_builder.functions import IfNull, Trim

REGISTRATION_FIELDS = (
	("uae_is_vat_registered", "uae_trn"),
	("uae_is_peppol_registered", "uae_tin"),
)


def execute() -> None:
	"""Customers made before the registration questions existed have a TRN or TIN but no answer. Mark
	them registered when the identifier is there and not registered when it is not. Answers already
	given are kept, and B2C customers are not asked."""
	customer = frappe.qb.DocType("Customer")

	for status_field, identifier_field in REGISTRATION_FIELDS:
		status = (
			Case()
			.when(Trim(IfNull(customer[identifier_field], "")) != "", "Yes")
			.else_("No")
		)
		(
			frappe.qb.update(customer)
			.set(customer[status_field], status)
			.where(IfNull(customer[status_field], "") == "")
			.where(IfNull(customer.uae_buyer_category, "") != "B2C")
		).run()
