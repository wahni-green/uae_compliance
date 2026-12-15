import frappe
from frappe import _

from uae_compliance.uae_compliance.utils.trn import validate_tin, validate_trn

# The form enforces these with mandatory_depends_on; this covers imports and the API.
CONDITIONAL_REGISTRATION_FIELDS = (
	("uae_licence_authority", "Trade License", "Licence Issuing Authority"),
	("uae_passport_country", "Passport", "Passport Issuing Country"),
)


def validate_trn_and_tin(doc, method=None):
	doc.uae_trn = validate_trn(doc.uae_trn, label=f"{doc.doctype} TRN")
	doc.uae_tin = validate_tin(doc.uae_tin, label=f"{doc.doctype} TIN")
	validate_legal_registration(doc)


def validate_legal_registration(doc) -> None:
	if doc.get("uae_legal_registration_id") and not doc.get("uae_legal_registration_type"):
		frappe.throw(
			_("Set the Legal Registration Type: a Legal Registration ID is entered."),
			title=_("Legal Registration"),
		)

	for fieldname, registration_type, label in CONDITIONAL_REGISTRATION_FIELDS:
		if doc.get("uae_legal_registration_type") == registration_type and not doc.get(fieldname):
			frappe.throw(
				_("Set the {0}: the Legal Registration Type is {1}.").format(label, registration_type),
				title=_("Legal Registration"),
			)


def warn_individual_with_business_category(doc, method=None) -> None:
	if doc.customer_type == "Individual" and doc.get("uae_buyer_category") in ("B2B", "B2G"):
		frappe.msgprint(
			_(
				"The Customer Type is Individual but the Buyer Category is {0}. The Buyer Category wins: "
				"sales to this customer are sent as e-invoices."
			).format(doc.uae_buyer_category),
			title=_("Buyer Category"),
			indicator="orange",
		)
