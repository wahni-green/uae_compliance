import frappe
from frappe.utils import flt, get_datetime, get_time, getdate

from uae_compliance.uae_compliance.constants.pint_ae import VOLUME_DISCOUNT_REASON_CODE
from uae_compliance.uae_compliance.utils.tax_account import (
	get_item_wise_vat_rates,
	get_output_vat_account,
	is_output_vat_account,
)


def get_output_vat_amount(doc, base: bool = False) -> float | None:
	"""Sum of only the tax rows posted to the company's configured Output VAT account (not every
	charge: freight, discount, ... are not VAT). Document currency, or company currency (AED) if
	`base`. None, not 0, when no Output VAT account is configured, so print formats can warn
	instead of printing a misleading zero."""
	company = doc.get("company")
	if not get_output_vat_account(company):
		return None

	field = "base_tax_amount" if base else "tax_amount"
	return sum(
		flt(tax.get(field))
		for tax in doc.get("taxes") or []
		if is_output_vat_account(tax.get("account_head"), company)
	)


def get_tax_invoice_data(doc) -> dict:
	"""Everything a tax invoice print format needs, in document currency and in AED, so that the
	templates carry no arithmetic. VAT per line is derived from the line's net amount and the VAT
	rate applied to it."""
	company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	conversion_rate = flt(doc.get("conversion_rate")) or 1
	rates = get_item_wise_vat_rates(doc.get("taxes") or [], doc.company)

	lines = []
	for item in doc.items:
		rate = rates.get(item.item_code)
		net = flt(item.net_amount)
		vat = flt(net * flt(rate) / 100, 2) if rate else 0.0
		lines.append(
			{
				"item": item,
				"vat_rate": rate,
				"vat_amount": vat,
				"base_vat_amount": flt(vat * conversion_rate, 2),
				"total": net + vat,
				"base_total": flt(flt(item.get("base_net_amount")) + vat * conversion_rate, 2),
			}
		)

	return {
		"company_currency": company_currency,
		"is_aed_company": company_currency == "AED",
		"is_foreign_currency": doc.currency != company_currency,
		"lines": lines,
		"vat": get_output_vat_amount(doc),
		"base_vat": get_output_vat_amount(doc, base=True),
	}


def get_original_invoice(doc) -> str | None:
	"""The invoice a credit note credits: the one it was returned against, or else the one chosen on
	it, as a credit note made from a returned Delivery Note has no `return_against`."""
	return doc.get("return_against") or doc.get("uae_original_invoice")


def get_value_before_credit_note(doc, issued_before=None) -> float:
	"""The invoice value (excluding VAT, in company currency) a credit note starts from: the original
	invoice value less the credit notes already submitted against it. `issued_before` restricts that
	to credit notes issued earlier, as returned by get_issue_order(); only the one-off
	backfill of credit notes from before the value was stored uses it."""
	original = get_original_invoice(doc)
	if not original:
		return 0.0

	invoice = frappe.qb.DocType("Sales Invoice")
	earlier = (
		frappe.qb.from_(invoice)
		.select(
			invoice.base_net_total.as_("total"),
			invoice.posting_date,
			invoice.posting_time,
			invoice.creation,
			invoice.name,
		)
		.where((invoice.return_against == original) | (invoice.uae_original_invoice == original))
		.where(invoice.docstatus == 1)
		.where(invoice.name != doc.get("name"))
		.run(as_dict=True)
	)
	if issued_before:
		earlier = [row for row in earlier if get_issue_order(row) < issued_before]
	earlier_total = sum(flt(row.total) for row in earlier)

	return flt(frappe.db.get_value("Sales Invoice", original, "base_net_total")) + earlier_total


def get_issue_order(row) -> tuple:
	"""Sort key for the order credit notes were issued in. Posting times come back from the database
	as timedeltas and from documents as strings, so they are normalized before being compared."""
	return (getdate(row.posting_date), get_time(row.posting_time or "00:00:00"), get_datetime(row.creation))


def is_volume_discount_credit_note(doc) -> bool:
	"""A volume discount credit note covers a period, not one invoice, so it carries no Original
	Invoice by design (rule ibr-055-ae): the print format must not warn that one is missing."""
	return doc.get("uae_credit_note_reason_code") == VOLUME_DISCOUNT_REASON_CODE


def get_credit_note_values(doc) -> dict:
	"""Figures a tax credit note must show (ER Art 60(1)), in company currency (AED): the original
	value, the corrected value, the difference and the tax on the difference. Several credit notes
	against one invoice each start from the value left after the earlier ones.

	The starting value is stored on the credit note when it is submitted, so reprinting it never
	changes with the order other credit notes were drafted in. A draft shows a live preview of the
	value left after the credit notes submitted so far.

	A volume discount credit note covers a period, not one invoice, so it has no original value to
	start from, and none to correct: original_value and corrected_value are None. The difference
	(the amount credited) and the tax on it are its own figures and are always returned."""
	difference = flt(doc.get("base_net_total"))
	tax_on_difference = get_output_vat_amount(doc, base=True)

	original = get_original_invoice(doc)
	if not original:
		return {
			"original_value": None,
			"difference": difference,
			"corrected_value": None,
			"tax_on_difference": tax_on_difference,
		}

	if doc.get("docstatus") == 1:
		before = flt(doc.get("uae_credit_note_original_value"))
	else:
		before = get_value_before_credit_note(doc)

	return {
		"original_value": before,
		"difference": difference,
		"corrected_value": before + difference,
		"tax_on_difference": tax_on_difference,
	}
