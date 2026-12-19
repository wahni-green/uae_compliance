"""Creating a draft Purchase Invoice from a received e-invoice.

The user gives the items; the rest comes from the e-invoice. Matching only looks at submitted
invoices, so the draft carries a reference to the e-invoice and is linked to it when submitted."""

import frappe
from frappe import _
from frappe.utils import flt

from uae_compliance.uae_compliance.constants.einvoice import DIRECTION_INBOUND, STATUS_INVALID
from uae_compliance.uae_compliance.einvoice import reconciliation as recon
from uae_compliance.uae_compliance.utils.company import is_uae_company

DRAFT_FIELD = "uae_received_einvoice"


@frappe.whitelist()
def get_draft_defaults(log: str) -> dict:
	"""What the dialog shows for a received e-invoice. Raises when no invoice can be made from it."""
	received = _get_creatable_log(log)
	return {
		"company": received.company,
		"supplier": received.supplier,
		"party_name": received.party_name,
		"bill_no": received.document_number,
		"bill_date": received.document_date,
		"currency": received.currency,
		"is_return": _is_return(received),
		"taxable": flt(received.taxable_amount),
		"tax": flt(received.tax_amount),
		"taxes_and_charges": _default_tax_template(received.company),
	}


@frappe.whitelist()
def create_purchase_invoice(
	log: str, supplier: str, items: str | list, taxes_and_charges: str | None = None
) -> str:
	"""Make a draft Purchase Invoice of a received e-invoice and return its name. `items` are rows of
	item_code, qty and rate."""
	frappe.has_permission("Purchase Invoice", "create", throw=True)
	received = _get_creatable_log(log)
	items = _clean_items(items)
	if not supplier or not frappe.db.exists("Supplier", supplier):
		frappe.throw(_("Choose the supplier of the e-invoice."))

	is_return = _is_return(received)
	doc = frappe.get_doc(
		{
			"doctype": "Purchase Invoice",
			"company": received.company,
			"supplier": supplier,
			"bill_no": received.document_number,
			"bill_date": received.document_date,
			# The e-invoice date is the likely tax period; the user can change it on the draft.
			"posting_date": received.document_date,
			"set_posting_time": 1,
			"currency": received.currency,
			"is_return": int(is_return),
			"taxes_and_charges": taxes_and_charges,
			DRAFT_FIELD: log,
			"items": [
				{
					"item_code": row["item_code"],
					# A return carries negative quantities.
					"qty": -abs(row["qty"]) if is_return else row["qty"],
					"rate": row["rate"],
				}
				for row in items
			],
		}
	)
	doc.insert()
	return doc.name


def link_on_submit(doc, method=None) -> None:
	"""A Purchase Invoice made from a received e-invoice is linked to it once submitted."""
	log = doc.get(DRAFT_FIELD)
	if not log:
		return

	linked_to = frappe.db.get_value(recon.LOG, log, "link_name")
	if linked_to and linked_to != doc.name:
		frappe.msgprint(
			_("{0} is already linked to {1}, so it is not linked to {2}.").format(log, linked_to, doc.name),
			alert=True,
		)
		return

	recon.set_link(log, doc.name, recon.MATCH_MANUAL)


def _get_creatable_log(log: str):
	received = frappe.get_doc(recon.LOG, log)
	if received.direction != DIRECTION_INBOUND:
		frappe.throw(_("{0} is not a received e-invoice.").format(log))

	if not is_uae_company(received.company):
		frappe.throw(_("{0} is not a UAE company.").format(received.company))

	if received.status == STATUS_INVALID:
		frappe.throw(_("{0} failed the checks, so no Purchase Invoice is made from it.").format(log))

	if received.link_name:
		frappe.throw(_("{0} is linked to {1}.").format(log, received.link_name))

	if received.recon_action:
		frappe.throw(_("{0} is ignored. Restore it first.").format(log))

	draft = frappe.db.get_value("Purchase Invoice", {DRAFT_FIELD: log, "docstatus": ("<", 2)})
	if draft:
		frappe.throw(
			_("{0} already has the Purchase Invoice {1}.").format(
				log, frappe.utils.get_link_to_form("Purchase Invoice", draft)
			)
		)

	return received


def _is_return(received) -> bool:
	return received.document_type in ("Credit Note", _("Credit Note"))


def _clean_items(items: str | list) -> list[dict]:
	rows = frappe.parse_json(items) if isinstance(items, str) else items
	cleaned = [
		{"item_code": row.get("item_code"), "qty": flt(row.get("qty")), "rate": flt(row.get("rate"))}
		for row in rows or []
		if row.get("item_code")
	]
	if not cleaned:
		frappe.throw(_("Add at least one item."))

	if any(row["qty"] <= 0 for row in cleaned):
		frappe.throw(_("The quantity of each item must be above zero."))

	return cleaned


def _default_tax_template(company: str) -> str | None:
	return frappe.db.get_value(
		"Purchase Taxes and Charges Template", {"company": company, "is_default": 1, "disabled": 0}
	)
