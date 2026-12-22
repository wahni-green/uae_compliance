"""Creating a draft Purchase Invoice, or a Purchase Receipt, from a received e-invoice.

The user gives the items; the rest comes from the e-invoice. Matching only looks at submitted
invoices, so the draft carries a reference to the e-invoice and is linked to it when submitted. A
Purchase Receipt is not an invoice and is never linked; the Purchase Invoice made from it is."""

import frappe
from frappe import _
from frappe.utils import flt

from uae_compliance.uae_compliance.constants.einvoice import DIRECTION_INBOUND, STATUS_INVALID
from uae_compliance.uae_compliance.einvoice import reconciliation as recon
from uae_compliance.uae_compliance.einvoice.received_lines import get_received_lines
from uae_compliance.uae_compliance.utils.company import is_uae_company

DRAFT_FIELD = "uae_received_einvoice"
INVOICE = "Purchase Invoice"
RECEIPT = "Purchase Receipt"
# The row fields that point at the Purchase Order and its row.
ORDER_FIELDS = {
	INVOICE: ("purchase_order", "po_detail"),
	RECEIPT: ("purchase_order", "purchase_order_item"),
}


@frappe.whitelist()
def get_draft_defaults(log: str) -> dict:
	"""What the dialog shows for a received e-invoice. Raises when no invoice can be made from it."""
	# The duplicate check waits for the document type, which the user chooses in the dialog.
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
		"lines": get_received_lines(received),
	}


@frappe.whitelist()
def create_purchase_invoice(
	log: str,
	supplier: str,
	items: str | list,
	taxes_and_charges: str | None = None,
	document_type: str = INVOICE,
	purchase_order: str | None = None,
) -> str:
	"""Make a draft Purchase Invoice or Purchase Receipt of a received e-invoice and return its name.
	`items` are rows of item_code, qty and rate. With `purchase_order`, the rows are linked to the rows
	of that order."""
	if document_type not in ORDER_FIELDS:
		frappe.throw(_("Choose to create a Purchase Invoice or a Purchase Receipt."))

	frappe.has_permission(document_type, "create", throw=True)
	received = _get_creatable_log(log, document_type)
	items = _clean_items(items)
	if not supplier or not frappe.db.exists("Supplier", supplier):
		frappe.throw(_("Choose the supplier of the e-invoice."))

	is_return = _is_return(received)
	rows = [
		{
			"item_code": row["item_code"],
			# A return carries negative quantities.
			"qty": -abs(row["qty"]) if is_return else row["qty"],
			"rate": row["rate"],
			"po_row": row["po_row"],
		}
		for row in items
	]
	if purchase_order:
		if is_return:
			frappe.throw(_("A return cannot be linked to a Purchase Order."))

		_link_to_order(rows, purchase_order, supplier, received.company, document_type)

	for row in rows:
		row.pop("po_row")

	values = {
		"doctype": document_type,
		"company": received.company,
		"supplier": supplier,
		"posting_date": received.document_date,
		"set_posting_time": 1,
		"currency": received.currency,
		"is_return": int(is_return),
		"taxes_and_charges": taxes_and_charges,
		DRAFT_FIELD: log,
		"items": rows,
	}
	if document_type == INVOICE:
		# The e-invoice date is the likely tax period; the user can change it on the draft.
		values.update({"bill_no": received.document_number, "bill_date": received.document_date})
	else:
		values["supplier_delivery_note"] = received.document_number

	doc = frappe.get_doc(values)
	doc.insert()
	return doc.name


def inherit_from_receipt(doc, method=None) -> None:
	"""A Purchase Invoice made from a Purchase Receipt of a received e-invoice belongs to it too.
	Receipts of different e-invoices leave it with none, as it matches no one of them; the invoice
	can be linked by hand. A reference taken from a receipt is dropped when that receipt leaves the
	invoice; one the user set on a draft made by Record Purchase is kept otherwise."""
	current = doc.get(DRAFT_FIELD)
	logs = _receipt_logs(doc.items)
	if len(logs) == 1:
		doc.set(DRAFT_FIELD, next(iter(logs)))
		return

	if len(logs) > 1:
		doc.set(DRAFT_FIELD, None)
		return

	before = doc.get_doc_before_save()
	inherited = _receipt_logs(before.items) if before else set()
	if current and current in inherited:
		doc.set(DRAFT_FIELD, None)


def _receipt_logs(items) -> set[str]:
	"""The e-invoices of the Purchase Receipts the rows are made from."""
	receipts = {row.purchase_receipt for row in items if row.get("purchase_receipt")}
	if not receipts:
		return set()

	return {
		log
		for log in frappe.get_all(
			RECEIPT, filters={"name": ("in", list(receipts)), "docstatus": ("<", 2)}, pluck=DRAFT_FIELD
		)
		if log
	}


def _link_to_order(rows: list[dict], purchase_order: str, supplier: str, company: str, document_type: str):
	"""Set the Purchase Order and its row on each row. A row the user linked to a row of the order
	keeps it; the others take the order's free rows of the same item in turn."""
	frappe.has_permission("Purchase Order", "read", purchase_order, throw=True)
	order = frappe.get_doc("Purchase Order", purchase_order)
	if (order.supplier, order.company, order.docstatus) != (supplier, company, 1):
		frappe.throw(
			_("{0} is not a submitted order of {1} for {2}.").format(purchase_order, supplier, company)
		)

	order_field, row_field = ORDER_FIELDS[document_type]
	free = {line.name: line for line in order.items}
	for row in rows:
		if not row["po_row"]:
			continue

		line = free.pop(row["po_row"], None)
		if not line:
			frappe.throw(
				_("{0} is not a row of the Purchase Order {1}, or is linked twice.").format(
					row["po_row"], purchase_order
				)
			)

		if line.item_code != row["item_code"]:
			frappe.throw(
				_("Row {0} of {1} is {2}, not {3}.").format(
					line.idx, purchase_order, line.item_code, row["item_code"]
				)
			)

		row[order_field], row[row_field] = purchase_order, line.name

	for row in rows:
		if row["po_row"]:
			continue

		match = next((line for line in free.values() if line.item_code == row["item_code"]), None)
		if not match:
			frappe.throw(_("{0} is not in the Purchase Order {1}.").format(row["item_code"], purchase_order))

		free.pop(match.name)
		row[order_field], row[row_field] = purchase_order, match.name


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


def _get_creatable_log(log: str, document_type: str | None = None):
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

	draft = document_type and frappe.db.get_value(document_type, {DRAFT_FIELD: log, "docstatus": ("<", 2)})
	if draft:
		frappe.throw(
			_("{0} already has the {1} {2}.").format(
				log, _(document_type), frappe.utils.get_link_to_form(document_type, draft)
			)
		)

	return received


def _is_return(received) -> bool:
	return received.document_type in ("Credit Note", _("Credit Note"))


def _clean_items(items: str | list) -> list[dict]:
	rows = frappe.parse_json(items) if isinstance(items, str) else items
	cleaned = [
		{
			"item_code": row.get("item_code"),
			"qty": flt(row.get("qty")),
			"rate": flt(row.get("rate")),
			"po_row": row.get("po_row"),
		}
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
