"""The item lines of a received e-invoice, as far as the log keeps them.

A log holds the XML, or the provider's document model. Only KGRN's model keeps the lines; the other
providers' models keep a count, so their lines are not shown."""

import json

from frappe.utils import flt
from lxml import etree

from uae_compliance.uae_compliance.einvoice.inbound import _NS, _text


def get_received_lines(received) -> list[dict]:
	"""Each line as `description`, `qty`, `rate` and `amount`. Empty when the log has no lines."""
	if received.xml:
		return _lines_of_xml(received.xml)

	return _lines_of_model(received.payload)


def _unit_price(price, base) -> float:
	"""A price is quoted for `base` units, one when it is not given."""
	return flt(price) / (flt(base) or 1)


def _lines_of_xml(xml: str) -> list[dict]:
	try:
		root = etree.fromstring(xml.encode())
	except etree.XMLSyntaxError:
		return []

	lines = []
	for line in root.xpath("cac:InvoiceLine | cac:CreditNoteLine", namespaces=_NS):
		lines.append(
			{
				"description": _text(line, "cac:Item/cbc:Name") or _text(line, "cac:Item/cbc:Description"),
				"qty": flt(_text(line, "cbc:InvoicedQuantity | cbc:CreditedQuantity")),
				"rate": _unit_price(
					_text(line, "cac:Price/cbc:PriceAmount"), _text(line, "cac:Price/cbc:BaseQuantity")
				),
				"amount": flt(_text(line, "cbc:LineExtensionAmount")),
			}
		)

	return lines


def _lines_of_model(payload: str | None) -> list[dict]:
	try:
		model = json.loads(payload or "{}")
	except ValueError:
		return []

	rows = ((model.get("document") or {}).get("InvoiceLine")) or []
	return [_kgrn_line(row) for row in rows if isinstance(row, dict) and row]


def _kgrn_line(row: dict) -> dict:
	item = row.get("InvoiceLine.LineItem") or {}
	quantity = row.get("InvoiceLine.InvoicedQuantity") or {}
	return {
		"description": item.get("InvoiceLine.Name") or item.get("InvoiceLine.Description") or "",
		"qty": flt(quantity.get("InvoiceLine.Quantity")),
		"rate": _unit_price(
			(item.get("PriceDetails") or {}).get("ItemNetPrice"),
			(item.get("PriceDetails") or {}).get("ItemPriceBaseQuantity"),
		),
		"amount": flt((row.get("LineExtensionAmount") or {}).get("InvoiceLine.InvoiceLineNetAmount")),
	}
