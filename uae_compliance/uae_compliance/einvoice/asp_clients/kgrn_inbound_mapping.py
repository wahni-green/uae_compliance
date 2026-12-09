"""A supplier invoice KGRN delivered, as the model `inbound.parse_document` describes.

The body is the invoice in KGRN's PINT V2.0 structure; what is about the delivery (the document type,
the Peppol transmission) is in `X-KGRN-*` headers. The whole body is kept in the model, as the log is
the record of what was received."""

from frappe.utils import flt

CREDIT_NOTE_TYPE_CODES = ("381", "261", "81")
TOTALS = "LegalMonetaryTotal.{0}.InvoiceLineAmount"


def inbound_model(body: dict, headers: dict) -> dict:
	"""`headers` are the request's `X-KGRN-*` headers, by lowercase name."""
	seller = body.get("AccountingSupplierParty") or {}
	buyer = body.get("AccountingCustomerParty") or {}
	totals = body.get("LegalMonetaryTotal") or {}
	return {
		"kind": "CreditNote" if _is_credit_note(body, headers) else "Invoice",
		"type_code": body.get("InvoiceTypeCode") or "",
		"number": body.get("InvoiceID") or body.get("ReferenceNumber") or "",
		# KGRN sends no document UUID; the Peppol transmission identifies the document.
		"uuid": headers.get("x-kgrn-instance-id") or "",
		"issue_date": body.get("IssueDate") or "",
		"currency": body.get("DocumentCurrencyCode") or "",
		"seller_tin": _address(
			(seller.get("AccountingSupplierParty.EndpointID") or {}).get(
				"AccountingSupplierParty.SellerElectronicAddress"
			)
		),
		"seller_trn": (seller.get("AccountingSupplierParty.TaxID") or {}).get("SellerTaxidentifier") or "",
		"seller_name": (seller.get("AccountingSupplierParty.PartyLegalEntity") or {}).get(
			"AccountingSupplierParty.RegistrationName"
		)
		or "",
		"buyer_tin": _address((buyer.get("EndpointID") or {}).get("BuyerElectronicAddress")),
		"buyer_trn": (buyer.get("PartyTaxScheme") or {}).get("BuyerTaxID") or "",
		"tax_total": flt(totals.get(TOTALS.format("TotalTaxAmount"))),
		"taxable": flt(totals.get(TOTALS.format("TaxExclusiveAmount"))),
		"payable": flt(totals.get(TOTALS.format("PayableAmount"))),
		"lines": len(body.get("InvoiceLine") or []),
		"document": body,
	}


def _is_credit_note(body: dict, headers: dict) -> bool:
	if headers.get("x-kgrn-doc-type"):
		return headers["x-kgrn-doc-type"] == "CREDIT_NOTE"

	return body.get("InvoiceTypeCode") in CREDIT_NOTE_TYPE_CODES


def _address(value: str | None) -> str:
	"""An electronic address without its scheme: `0235:1010101011` is `1010101011`."""
	return (value or "").split(":")[-1]
