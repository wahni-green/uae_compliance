"""Translation between our invoice model and the Omega One API: what goes out, and what comes back.

Pure functions, apart from the country lookup, so the adapter stays about the conversation."""

from datetime import datetime

import frappe
from frappe import _
from frappe.utils import cint, flt

from uae_compliance.uae_compliance.constants.einvoice import (
	STATUS_CLEARED,
	STATUS_DELIVERED,
	STATUS_REJECTED,
	STATUS_SUBMITTED,
)

# Omega One names the emirates by two letters, PINT AE by three.
EMIRATE_CODES = {"AUH": "AD", "DXB": "DU", "SHJ": "SH", "AJM": "AJ", "UAQ": "UQ", "RAK": "RK", "FUJ": "FU"}
# What e-invoicing said (`einvoiceStatus`): accepted is sent with the FTA's copy on its way, reported is
# final, rejected is a refusal.
EINVOICE_STATUSES = {
	"waiting": STATUS_SUBMITTED,
	"accepted": STATUS_DELIVERED,
	"reported": STATUS_CLEARED,
	"rejected": STATUS_REJECTED,
}
CREDIT_NOTE_TYPE_CODES = ("381", "81")
TOLERANCE = 0.01


def party_payload(party: dict) -> dict:
	"""A customer for `POST /customers`. The ledger name must be unique in the company."""
	address = party.get("address") or {}
	return {
		"name": party["legal_name"][:300],
		"trn": party.get("trn") or None,
		"address": _clean(
			{
				"line1": address.get("street"),
				"city": address.get("city"),
				"emirate": EMIRATE_CODES.get(address.get("subdivision")),
				"country": _country_name(address.get("country")),
			}
		),
	}


def item_payload(line: dict) -> dict:
	"""An item for `POST /items`, priced at what the invoice charges."""
	return {
		"name": line["name"],
		"kind": "service" if line["item_type"] == "Services" else "goods",
		"taxCategory": line["category_code"],
		"vatRate": line["rate"] if line["category_code"] not in ("E", "O") else None,
		"price": line["net_price"],
	}


def invoice_payload(model: dict, customer_id: int) -> dict:
	"""A draft sales invoice. Lines carry the net price, so a discount cannot make Omega One's figures
	drift by rounding; the totals are compared before the invoice is posted."""
	payload = {
		"customerId": customer_id,
		"date": model["issue_date"],
		"dueDate": model.get("due_date"),
		"reference": model["number"],
		"lines": [_line_payload(line) for line in model["lines"]],
		"post": False,
	}
	if model.get("exchange_rate"):
		payload["currency"] = model["currency"]
		payload["exchangeRate"] = model["exchange_rate"]

	return _clean(payload)


def credit_note_payload(model: dict, lines: list[dict] | None) -> dict:
	"""A draft credit note. Without `lines` Omega One credits what is left of the invoice."""
	credit = model.get("credit_note") or {}
	return _clean(
		{
			"date": model["issue_date"],
			"reason": credit.get("reason_code"),
			"reference": model["number"],
			"lines": lines,
			"post": False,
		}
	)


def credit_lines(model: dict, original: dict) -> list[dict] | None:
	"""The invoice lines a credit note credits, found by item name; when an item is on several lines,
	by the net price as well, as the return row carries no link to the line it credits. None when it
	credits them all."""
	unused = list(original["lines"])
	lines = []
	for line in model["lines"]:
		named = [row for row in unused if row["item"] == line["name"]]
		priced = [
			row for row in named if abs(flt(row.get("netUnitPrice")) - flt(line["net_price"])) < TOLERANCE
		]
		match = (priced or named or [None])[0]
		if not match:
			raise ValueError(_("Omega One's invoice has no line for {0}.").format(line["name"]))

		unused.remove(match)
		lines.append({"lineNo": match["lineNo"], "quantity": line["quantity"]})

	credits_everything = not unused and all(
		flt(row["quantity"]) == flt(line["quantity"])
		for row, line in zip(original["lines"], model["lines"], strict=False)
	)
	return None if credits_everything else lines


def totals_differ(model: dict, document: dict) -> str:
	"""A message when Omega One's figures are not ours, else an empty string."""
	totals = model["totals"]
	pairs = (
		(_("net amount"), totals["line_total"], document.get("netAmount")),
		(_("VAT"), totals["tax_total"], document.get("vatAmount")),
		(_("total"), totals["tax_inclusive"], document.get("totalAmount")),
	)
	return "; ".join(
		_("{0} is {1} in Omega One and {2} here").format(label, flt(theirs), flt(ours))
		for label, ours, theirs in pairs
		if abs(flt(ours) - flt(theirs)) > TOLERANCE
	)


def map_status(document: dict) -> tuple[str, str]:
	"""Our status and the text to show for an Omega One document.

	Tally creating a document (`sent`) is not e-invoicing accepting it: once Tally has it, the status
	is e-invoicing's own answer, and until it answers the document stays Submitted. A refusal by Tally
	stays Submitted: the document is corrected in Omega One, under the same number, and goes on."""
	message = document.get("tallyMessage") or ""
	tally = document.get("tallyStatus")
	if tally == "sent":
		status = EINVOICE_STATUSES.get(document.get("einvoiceStatus"), STATUS_SUBMITTED)
		return status, document.get("einvoiceMessage") or message
	if tally == "failed":
		return STATUS_SUBMITTED, _(
			"Tally refused the document: {0}. Correct it in Omega One; this status updates once it is accepted."
		).format(message or _("no reason given"))
	if tally == "cancelled":
		return STATUS_REJECTED, _("Cancelled in Omega One")

	return STATUS_SUBMITTED, message


def inbound_model(row: dict, lines: int) -> dict:
	"""A received invoice in the shape `inbound.parse_document` gives. Omega One does not give the
	buyer's or the seller's TIN, so those checks have nothing to compare."""
	seller = row.get("seller") or {}
	return {
		"kind": "CreditNote" if row.get("invoiceTypeCode") in CREDIT_NOTE_TYPE_CODES else "Invoice",
		"type_code": row.get("invoiceTypeCode") or "",
		"number": row.get("number") or "",
		"uuid": row.get("guid") or "",
		"issue_date": (row.get("issueDate") or "")[:10],
		"currency": row.get("currency") or "AED",
		"seller_tin": "",
		"seller_trn": seller.get("trn") or "",
		"seller_name": seller.get("name") or "",
		"buyer_tin": "",
		"buyer_trn": "",
		"tax_total": flt(row.get("vatAmount")),
		"payable": flt(row.get("totalAmount")),
		"taxable": flt(row.get("netAmount")),
		"lines": cint(lines),
	}


def omega_time(value: datetime) -> str:
	return value.strftime("%Y-%m-%dT%H:%M:%S")


def problems(error: dict) -> str:
	"""The text of an Omega One error: its message and, for failed checks, each check."""
	details = error.get("details")
	if isinstance(details, list):
		details = "; ".join(
			f"{d.get('rule')}: {d.get('message')}" if isinstance(d, dict) else str(d) for d in details
		)

	return "; ".join(text for text in (error.get("message"), details) if text) or error.get("code") or ""


def _line_payload(line: dict) -> dict:
	return _clean(
		{
			"item": line["name"],
			"description": line["description"] if line["description"] != line["name"] else None,
			"quantity": line["quantity"],
			"unitPrice": line["net_price"],
			"taxCategory": line["category_code"],
		}
	)


def _country_name(code: str | None) -> str | None:
	if not code or code.upper() == "AE":
		return "United Arab Emirates"

	return frappe.db.get_value("Country", {"code": code.lower()}, "name")


def _clean(payload: dict) -> dict:
	return {key: value for key, value in payload.items() if value not in (None, "")}
