"""Our invoice model as the body KGRN's outbound API v2 takes: the UAE PINT V2.0 structure.

KGRN builds the UBL document itself, so this is the invoice's fields under KGRN's names (see
`asp/kgrn/AR Integration/Field-Reference.csv`), not the XML. KGRN recomputes the totals and the VAT
breakdown from the lines, so a line carries its net amount and prices and the document sends no
breakdown.

Types follow KGRN's structure: the 16 numeric fields are JSON numbers and everything else is a
string. A code is always a string, as JSON would lose the leading zeros of `"00000000"`."""

from uae_compliance.uae_compliance.constants.pint_ae import (
	ENDPOINT_SCHEME,
	LEGAL_REGISTRATION_TYPES,
	NO_VAT_CATEGORY_CODES,
)

# Where the registration number goes, by the type's agency ID.
SELLER_REGISTRATION_FIELDS = {
	"TL": "SellerCommercialorTradelicense",
	"EID": "SellerEmiratesID",
	"PAS": "SellerPassport",
	"CD": "SellerCabinetDecision",
}
BUYER_REGISTRATION_FIELDS = {
	"TL": "BuyerCommercialorTradelicense",
	"EID": "BuyerEmiratesID",
	"PAS": "BuyerPassport",
	"CD": "BuyerCabinetDecision",
}
GTIN_SCHEME = "0160"
HS_LIST = "HS"
SAC_SCHEME = "SAC"
MARGIN_SCHEME_NOTE = "Margin scheme goods"
# KGRN takes an invoice without payment means (a deemed supply) as a credit transfer and then asks for an
# account number, so such an invoice says "instrument not defined", which needs none. A credit note has
# no payment means and KGRN accepts it empty.
PAYMENT_MEANS_NOT_DEFINED = "1"


def invoice_payload(model: dict) -> dict:
	"""The request body for one invoice. `PushState` is always `submit`: an absent value would also
	submit, but a send should say so."""
	return PayloadBuilder(model).build()


class PayloadBuilder:
	def __init__(self, model: dict):
		self.model = model
		self.credit = model.get("credit_note")
		self.seller = model["seller"]
		self.buyer = model["buyer"]
		self.totals = model["totals"]

	def build(self) -> dict:
		payload = {
			"PushState": "submit",
			**self._header(),
			"BillingReference": self._billing_reference(),
			"AccountingSupplierParty": self._seller(),
			"AccountingCustomerParty": self._buyer(),
			"PaymentMeans": {"PaymentMeansCode": self._payment_means_code()},
			"LegalMonetaryTotal": self._totals(),
			"InvoiceLine": [self._line(line) for line in self.model["lines"]],
		}
		if self.model.get("delivery"):
			payload["Delivery"] = self._delivery(self.model["delivery"])

		return payload

	def _payment_means_code(self) -> str:
		if self.credit:
			return ""

		return self.model.get("payment_means_code") or PAYMENT_MEANS_NOT_DEFINED

	# ------------------------------------------------------------------ header

	def _header(self) -> dict:
		model = self.model
		period = model.get("invoice_period") or {}
		return {
			"ReferenceNumber": model["number"],
			"InvoiceID": model["number"],
			"edelivery": "Peppol",
			"IssueDate": model["issue_date"],
			"IssueTime": _time(model.get("issue_time")),
			"DueDate": self._due_date(),
			"InvoiceTypeCode": model["type_code"],
			"DocumentCurrencyCode": model["currency"],
			"VATCurrencyCode": model.get("tax_currency") or "",
			"ExchangeRate": _text(model.get("exchange_rate")),
			"TotalVATamountinAccountingCurrency": _text(
				self.totals["tax_total_aed"] if model.get("tax_currency") else None
			),
			"Invoicetransactiontypecode": model["transaction_flags"],
			"VATtaxpointdate": model.get("vat_point_date") or "",
			"BuyerReference": model.get("buyer_reference") or "",
			"PrincipleID": model.get("principal_id") or "",
			"BeneficiaryID": model.get("beneficiary_id") or "",
			"InvoicePeriod.StartDate": period.get("start") or "",
			"InvoicePeriod.EndDate": period.get("end") or "",
			"FrequencyofBilling": period.get("frequency") or "",
		}

	def _due_date(self) -> str:
		"""KGRN asks for a due date on an invoice, so one without a due date is due when issued. A
		credit note and a deemed supply have none (rules ibr-191-ae)."""
		if self.credit or not self.model.get("payment_means_code"):
			return ""

		return self.model.get("due_date") or self.model["issue_date"]

	def _billing_reference(self) -> list[dict]:
		# A volume discount credit note has no preceding number: it covers a period rather than one
		# invoice, and must carry no Billing Reference at all (rule ibr-055-ae), not one with an empty ID.
		if not self.credit or not self.credit.get("preceding_number"):
			return []

		return [
			{
				"BillingReference.InvoiceDocumentReference.ID": self.credit["preceding_number"] or "",
				"BillingReference.InvoiceDocumentReference.IssueDate": self.credit["preceding_date"] or "",
				"Creditnotereasoncode": self.credit["reason_code"] or "",
			}
		]

	# ------------------------------------------------------------------ parties

	def _seller(self) -> dict:
		seller = self.seller
		agency = LEGAL_REGISTRATION_TYPES.get(seller.get("legal_type"))
		address = seller["address"]
		return {
			"AccountingSupplierParty.EndpointID": {
				"AccountingSupplierParty.schemeID": ENDPOINT_SCHEME,
				"AccountingSupplierParty.SellerElectronicAddress": seller["endpoint"],
			},
			"AccountingSupplierParty.PartyIdentification": [
				{
					"Selleridentifier": seller["trn"] or "",
					"SellerSchemeidentifier": ENDPOINT_SCHEME,
					"Sellerlegalregistrationidentifier": seller["legal_id"] or "",
					"SellerLegalSchemeIdentifier": ENDPOINT_SCHEME,
					"SellerLegalRegistrationType": agency or "",
					**_registration(SELLER_REGISTRATION_FIELDS, agency, seller),
					"SellerAuthorityname": seller.get("authority") or "" if agency == "TL" else "",
					"SellerPassportIssuingCountrycode": _passport_country(agency, seller),
				}
			],
			"AccountingSupplierParty.PartyName": {"AccountingSupplierParty.Name": seller["name"]},
			"AccountingSupplierParty.PostalAddress": {
				"AccountingSupplierParty.StreetName": address.get("street") or "",
				"AccountingSupplierParty.CityName": address.get("city") or "",
				"AccountingSupplierParty.CitySubdivisionName": address.get("subdivision") or "",
				"AccountingSupplierParty.Country": {
					"AccountingSupplierParty.IdentificationCode": address.get("country") or "AE"
				},
			},
			"AccountingSupplierParty.TaxID": {
				"SellerTaxidentifier": seller["trn"] or "",
				"SellerTaxSchemeID": "VAT",
			},
			"AccountingSupplierParty.PartyLegalEntity": {
				"AccountingSupplierParty.RegistrationName": seller["legal_name"]
			},
		}

	def _buyer(self) -> dict:
		buyer = self.buyer
		agency = LEGAL_REGISTRATION_TYPES.get(buyer.get("legal_type"))
		address = buyer["address"]
		party = {
			"EndpointID": {
				"BuyerElectronicAddressSchemeID": ENDPOINT_SCHEME,
				"BuyerElectronicAddress": buyer["endpoint"],
			},
			"PartyName": {"TradingName": buyer["name"]},
			"PostalAddress": {
				"StreetName": address.get("street") or "",
				"CityName": address.get("city") or "",
				"CitySubdivisionName": address.get("subdivision") or "",
				"Country": {"IdentificationCode": address.get("country") or "AE"},
			},
			"PartyTaxScheme": {
				"BuyerTaxID": buyer["trn"] or "",
				"TaxScheme": {
					"BuyerTaxSchemeID": "VAT",
					"Buyerlegalregistrationidentifiertype": agency or "",
					**_registration(BUYER_REGISTRATION_FIELDS, agency, buyer),
					"BuyerAuthorityName": buyer.get("authority") or "" if agency == "TL" else "",
					"BuyerPassportIssuingCountrycode": _passport_country(agency, buyer),
				},
				"PartyLegalEntity": {"RegistrationName": buyer["legal_name"]},
			},
		}
		if buyer["legal_id"]:
			party["PartyTaxScheme"]["PartyLegalEntity"]["CompanyID"] = {
				"BuyerLegalRegistrationSchemeID": ENDPOINT_SCHEME,
				"BuyerLegalRegistrationIdentifier": buyer["legal_id"],
			}

		return party

	@staticmethod
	def _delivery(details: dict) -> dict:
		return {
			"Delivery.ActualDeliveryDate": details["date"],
			"Delivery.DeliveryLocation": {
				"Delivery.PostalAddress": {
					"Delivery.StreetName": details.get("street") or "",
					"Delivery.CityName": details.get("city") or "",
					"Delivery.CitySubdivisionName": details.get("subdivision") or "",
					"Delivery.Country": {"Delivery.IdentificationCode": details["country"]},
				}
			},
		}

	# ------------------------------------------------------------------ amounts and lines

	def _totals(self) -> dict:
		totals = self.totals
		prefix = "LegalMonetaryTotal"
		return {
			f"{prefix}.LineExtensionAmount.InvoiceLineAmount": totals["line_total"],
			f"{prefix}.TaxExclusiveAmount.InvoiceLineAmount": totals["tax_exclusive"],
			f"{prefix}.TaxInclusiveAmount.InvoiceLineAmount": totals["tax_inclusive"],
			f"{prefix}.PayableAmount.InvoiceLineAmount": totals["payable"],
			f"{prefix}.TotalTaxAmount.InvoiceLineAmount": totals["tax_total"],
			"PayableRoundingAmount": totals["rounding"] or "",
		}

	def _line(self, line: dict) -> dict:
		quantity = {
			"InvoiceLine.unitCode": line["unit_code"],
			"InvoiceLine.Quantity": _text(line["quantity"]),
		}
		if line["category_code"] == "N":
			quantity["InvoiceLine.Note"] = MARGIN_SCHEME_NOTE

		return {
			"InvoiceLine.InvoiceLineIdentifier": str(line["id"]),
			"InvoiceLine.InvoicedQuantity": quantity,
			"LineExtensionAmount": {"InvoiceLine.InvoiceLineNetAmount": line["net_amount"]},
			"InvoiceLine.LineItem": self._line_item(line),
		}

	def _line_item(self, line: dict) -> dict:
		item = {
			"InvoiceLine.Description": line["description"],
			"InvoiceLine.Name": line["name"],
			"Typeofgoodsorservices": line.get("nature_code") or "",
			"Itemtype": line["item_type"],
			"ClassifiedTaxCategory": self._tax_category(line),
			"LineAllowanceCharge": [],
			"PriceDetails": {
				"ItemPriceBaseQuantity": "1",
				"ItemPriceBaseQuantityUOMC": line["unit_code"],
				"ItemNetPrice": line["net_price"],
				"ItemPriceDiscount": line["discount"],
				"ItemGrossPrice": line["gross_price"],
			},
		}
		if line.get("sac_code"):
			item["ServiceAccountingcode"] = line["sac_code"]
			item["ServiceAccountingSchemeidentifier"] = SAC_SCHEME
		if line.get("hs_code"):
			item["CommodityClassification"] = {
				"CommodityClassification.listID": HS_LIST,
				"CommodityClassification.Itemcode": line["hs_code"],
			}
		if line.get("gtin"):
			item["StandardItemIdentification"] = {
				"InvoiceLine.StandardItemIdentification.schemeID": line["gtin"],
				"InvoiceLine.StandardItemIdentification.SchemeIDCode": GTIN_SCHEME,
			}

		return item

	@staticmethod
	def _tax_category(line: dict) -> dict:
		# An exempt or out of scope category has no rate, but KGRN asks for the field.
		no_vat = line["category_code"] in NO_VAT_CATEGORY_CODES
		return {
			"ClassifiedTaxCategory.ID": line["category_code"],
			"ClassifiedTaxCategory.Percent": "0" if no_vat else _text(line["rate"]),
			"ClassifiedTaxCategory.TaxSchemeId": "VAT",
			"ClassifiedTaxCategory.TaxExemptionReasonCode": line.get("exemption_reason_code") or "",
		}


def problems(result: dict) -> str:
	"""Why KGRN refused an invoice, as text: each rule that failed with the field and KGRN's advice,
	else its message."""
	lines = []
	for error in result.get("errors") or []:
		text = f"{error.get('rule')}: {error.get('message')}"
		if error.get("field"):
			text += f" [{error['field']}]"
		if error.get("fix"):
			text += f" ({error['fix']})"
		lines.append(text)

	return "; ".join(lines) or result.get("message") or result.get("errorCode") or ""


def _registration(fields: dict, agency: str | None, party: dict) -> dict:
	"""The registration number under the field its type names."""
	return {fields[agency]: party["legal_id"] or ""} if agency in fields and party["legal_id"] else {}


def _passport_country(agency: str | None, party: dict) -> str:
	return (party.get("passport_country") or "") if agency == "PAS" else ""


def _time(value: str | None) -> str:
	"""KGRN takes the time without the UTC offset."""
	return (value or "")[:8]


def _text(value) -> str:
	"""A number as KGRN's string field wants it: `5` for 5.0, `2.5` for 2.5, and nothing for None."""
	if value is None or value == "":
		return ""

	if isinstance(value, float):
		return f"{value:.6f}".rstrip("0").rstrip(".")

	return str(value)
