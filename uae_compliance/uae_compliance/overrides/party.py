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


def validate_customer_identifiers(doc, method=None) -> None:
	"""The form enforces these with depends_on; this covers imports and the API. A B2C buyer has no
	identifiers to ask for."""
	# The Buyer Category is a mandatory field, which Frappe checks after this.
	if not doc.get("uae_buyer_category") or doc.uae_buyer_category == "B2C":
		return

	for fieldname, label in (
		("uae_is_vat_registered", "VAT Registered"),
		("uae_is_peppol_registered", "Peppol Registered"),
	):
		if not doc.get(fieldname):
			frappe.throw(_("Set {0}.").format(_(label)), title=_("Buyer Registration"))

	if doc.uae_is_vat_registered == "Yes" and not doc.uae_trn:
		frappe.throw(_("Set the TRN: the customer is VAT Registered."), title=_("VAT Registration"))

	if doc.uae_is_peppol_registered == "Yes" and not doc.uae_tin:
		frappe.throw(_("Set the TIN: the customer is Peppol Registered."), title=_("Peppol Registration"))

	if "Yes" in (doc.uae_is_vat_registered, doc.uae_is_peppol_registered):
		# Only a buyer on neither register is asked, so an old answer would be stale.
		doc.uae_is_export_customer = ""
		return

	if not doc.get("uae_is_export_customer"):
		frappe.throw(_("Set Export Customer."), title=_("Buyer Registration"))

	if doc.uae_is_export_customer == "No" and not doc.uae_legal_registration_id:
		frappe.throw(
			_("Set the Legal Registration Type and ID: the customer is not registered for VAT or Peppol."),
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
