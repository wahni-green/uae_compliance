import json
import os
import unittest
from unittest.mock import MagicMock, patch

import requests

from uae_compliance.exceptions import (
	GatewayTimeoutError,
	ServiceProviderError,
	ServiceProviderLimitExceededError,
)
from uae_compliance.uae_compliance.constants.einvoice import (
	STATUS_CLEARED,
	STATUS_REJECTED,
	STATUS_SUBMITTED,
)
from uae_compliance.uae_compliance.einvoice.asp_client import OutgoingDocument, ProviderConfig
from uae_compliance.uae_compliance.einvoice.asp_clients import kgrn_mapping as mapping
from uae_compliance.uae_compliance.einvoice.asp_clients.kgrn import KgrnASP
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.pint_ae_builder import build_document
from uae_compliance.uae_compliance.einvoice.test_pint_ae import EInvoiceTestCase

POST = "uae_compliance.uae_compliance.einvoice.asp_clients.kgrn.requests.post"
# KGRN's own list of every field, kept locally with the rest of its documents (not committed).
STRUCTURE = os.path.join(
	os.path.dirname(__file__), *[".."] * 4, "asp", "kgrn", "AR Integration", "API-Structure.json"
)


def reply(status=201, **body):
	response = MagicMock()
	response.status_code = status
	response.json.return_value = body
	return response


def sent(**changes):
	"""KGRN's answer to a send that cleared, with the result's own fields changed."""
	result = {
		"success": True,
		"recordId": "rec-1",
		"uuid": "u-1",
		"status": "cleared",
		"pushState": "submit",
		"submitted": True,
		"peppol": {"status": "SUCCESS", "messageId": "m-1", "instanceIdentifier": "i-1"},
		"message": "Submitted and cleared by the Access Point",
		**changes,
	}
	return reply(201, success=True, results=[result])


def refused(**result):
	return reply(207, success=False, results=[{"success": False, **result}])


def paths(node, prefix=""):
	"""Every key of a payload as a path, with list positions left out: `A.B.C`."""
	if isinstance(node, dict):
		for key, value in node.items():
			yield from paths(value, f"{prefix}.{key}" if prefix else key)
		if not node:
			yield prefix
	elif isinstance(node, list):
		yield prefix
		for item in node:
			yield from paths(item, prefix)
	else:
		yield prefix


class KgrnTestCase(EInvoiceTestCase):
	def setUp(self):
		super().setUp()
		self.provider = KgrnASP(
			ProviderConfig(
				company=self.company,
				environment="Sandbox",
				endpoint_url="https://uat.kgrn.example/",
				client_secret="kgrn_out_token",
			)
		)

	def document(self, doc=None):
		doc = doc or self.invoice(submit=True)
		xml, _summary, model = build_document(doc)
		return OutgoingDocument(number=doc.name, uuid="u-1", xml=xml, model=model)

	def credit_note(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		original = self.invoice(submit=True)
		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Returned"
		credit.uae_credit_note_reason_code = "DL8.61.1.D"
		credit.items[0].qty = -1
		credit.insert()
		return original, credit


class TestPayload(KgrnTestCase):
	def test_an_invoice_carries_its_figures_under_kgrns_names(self):
		document = self.document()
		model = document.model
		payload = mapping.invoice_payload(model)

		self.assertEqual(payload["PushState"], "submit")
		self.assertEqual(payload["ReferenceNumber"], document.number)
		self.assertEqual(payload["InvoiceID"], document.number)
		self.assertEqual(payload["InvoiceTypeCode"], "380")
		self.assertEqual(payload["Invoicetransactiontypecode"], "00000000")
		self.assertEqual(payload["DocumentCurrencyCode"], "AED")
		self.assertEqual(payload["IssueDate"], model["issue_date"])
		self.assertRegex(payload["IssueTime"], r"^\d\d:\d\d:\d\d$")
		self.assertEqual(payload["BillingReference"], [])
		self.assertEqual(payload["PaymentMeans"]["PaymentMeansCode"], "1")

		totals = payload["LegalMonetaryTotal"]
		self.assertEqual(totals["LegalMonetaryTotal.LineExtensionAmount.InvoiceLineAmount"], 2000)
		self.assertEqual(totals["LegalMonetaryTotal.TotalTaxAmount.InvoiceLineAmount"], 100)
		self.assertEqual(totals["LegalMonetaryTotal.PayableAmount.InvoiceLineAmount"], 2100)
		self.assertEqual(totals["PayableRoundingAmount"], "")

		line = payload["InvoiceLine"][0]
		self.assertEqual(line["InvoiceLine.InvoicedQuantity"]["InvoiceLine.Quantity"], "2")
		self.assertEqual(line["LineExtensionAmount"]["InvoiceLine.InvoiceLineNetAmount"], 2000)
		item = line["InvoiceLine.LineItem"]
		self.assertEqual(item["ClassifiedTaxCategory"]["ClassifiedTaxCategory.ID"], "S")
		self.assertEqual(item["ClassifiedTaxCategory"]["ClassifiedTaxCategory.Percent"], "5")
		self.assertEqual(item["PriceDetails"]["ItemNetPrice"], 1000)
		self.assertEqual(item["LineAllowanceCharge"], [])

	def test_the_parties_carry_their_registrations(self):
		model = self.document().model
		payload = mapping.invoice_payload(model)
		seller = payload["AccountingSupplierParty"]
		buyer = payload["AccountingCustomerParty"]

		self.assertEqual(
			seller["AccountingSupplierParty.TaxID"]["SellerTaxidentifier"], model["seller"]["trn"]
		)
		self.assertEqual(
			seller["AccountingSupplierParty.EndpointID"]["AccountingSupplierParty.schemeID"], "0235"
		)
		self.assertEqual(buyer["EndpointID"]["BuyerElectronicAddress"], model["buyer"]["endpoint"])
		self.assertEqual(buyer["PartyTaxScheme"]["BuyerTaxID"], model["buyer"]["trn"])

	def test_a_registration_goes_under_the_field_of_its_type(self):
		model = self.document().model
		model["seller"].update(legal_type="Trade License", legal_id="CN-1", authority="DED")
		model["buyer"].update(legal_type="Emirates ID", legal_id="784-1", authority="ignored")
		payload = mapping.invoice_payload(model)

		seller = payload["AccountingSupplierParty"]["AccountingSupplierParty.PartyIdentification"][0]
		self.assertEqual(seller["SellerLegalRegistrationType"], "TL")
		self.assertEqual(seller["SellerCommercialorTradelicense"], "CN-1")
		self.assertEqual(seller["SellerAuthorityname"], "DED")
		self.assertNotIn("SellerEmiratesID", seller)

		scheme = payload["AccountingCustomerParty"]["PartyTaxScheme"]
		self.assertEqual(scheme["TaxScheme"]["Buyerlegalregistrationidentifiertype"], "EID")
		self.assertEqual(scheme["TaxScheme"]["BuyerEmiratesID"], "784-1")
		self.assertEqual(scheme["TaxScheme"]["BuyerAuthorityName"], "")

	def test_a_deemed_supply_says_the_payment_instrument_is_not_defined(self):
		model = self.document().model
		model["payment_means_code"] = None

		self.assertEqual(mapping.invoice_payload(model)["PaymentMeans"]["PaymentMeansCode"], "1")

	def test_a_credit_note_refers_to_its_invoice_and_has_no_due_date_or_payment_means(self):
		original, credit = self.credit_note()
		payload = mapping.invoice_payload(self.document(credit).model)

		self.assertEqual(payload["InvoiceTypeCode"], "381")
		self.assertEqual(payload["DueDate"], "")
		self.assertEqual(payload["PaymentMeans"]["PaymentMeansCode"], "")
		reference = payload["BillingReference"][0]
		self.assertEqual(reference["BillingReference.InvoiceDocumentReference.ID"], original.name)
		self.assertEqual(reference["Creditnotereasoncode"], "DL8.61.1.D")
		self.assertEqual(
			payload["InvoiceLine"][0]["InvoiceLine.InvoicedQuantity"]["InvoiceLine.Quantity"], "1"
		)

	def test_a_volume_discount_credit_note_has_no_billing_reference(self):
		"""A volume discount credit note covers a period, not one invoice, so it must carry no Billing
		Reference at all (rule ibr-055-ae) - not one with an empty ID - even where an Original Invoice
		happens to be set on the document."""
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		original = self.invoice(submit=True)
		credit = make_return_doc("Sales Invoice", original.name)
		credit.uae_emirate = "Dubai"
		credit.uae_credit_note_reason = "Volume discount"
		credit.uae_credit_note_reason_code = "VD"
		credit.items[0].qty = -1
		credit.insert()

		payload = mapping.invoice_payload(self.document(credit).model)
		self.assertEqual(payload["BillingReference"], [])

	def test_an_invoice_without_a_due_date_is_due_when_issued(self):
		model = self.document().model
		model["due_date"] = None
		self.assertEqual(mapping.invoice_payload(model)["DueDate"], model["issue_date"])

		model["due_date"] = "2031-01-31"
		self.assertEqual(mapping.invoice_payload(model)["DueDate"], "2031-01-31")

	def test_an_exempt_line_has_a_zero_rate_and_its_reason(self):
		doc = self.invoice([{"item_code": "_Test EInv Exempt", "rate": 500, "qty": 1}], submit=True)
		item = mapping.invoice_payload(self.document(doc).model)["InvoiceLine"][0]["InvoiceLine.LineItem"]

		self.assertEqual(item["ClassifiedTaxCategory"]["ClassifiedTaxCategory.ID"], "E")
		self.assertEqual(item["ClassifiedTaxCategory"]["ClassifiedTaxCategory.Percent"], "0")
		self.assertEqual(
			item["ClassifiedTaxCategory"]["ClassifiedTaxCategory.TaxExemptionReasonCode"], "DL8.46.1"
		)

	def test_the_numeric_fields_are_numbers_and_the_rest_are_strings(self):
		payload = mapping.invoice_payload(self.document().model)
		numbers = [
			*payload["LegalMonetaryTotal"].values(),
			payload["InvoiceLine"][0]["LineExtensionAmount"]["InvoiceLine.InvoiceLineNetAmount"],
			*[
				payload["InvoiceLine"][0]["InvoiceLine.LineItem"]["PriceDetails"][key]
				for key in ("ItemNetPrice", "ItemPriceDiscount", "ItemGrossPrice")
			],
		]

		self.assertTrue(all(isinstance(value, int | float) or value == "" for value in numbers))
		self.assertIsInstance(payload["Invoicetransactiontypecode"], str)
		self.assertIsInstance(
			payload["InvoiceLine"][0]["InvoiceLine.InvoicedQuantity"]["InvoiceLine.Quantity"], str
		)

	@unittest.skipUnless(os.path.exists(STRUCTURE), "KGRN's documents are not on this machine")
	def test_every_field_we_send_is_one_kgrn_knows(self):
		with open(STRUCTURE) as f:
			known = set(paths(json.load(f)))

		for doc in (self.invoice(submit=True), self.credit_note()[1]):
			unknown = set(paths(mapping.invoice_payload(self.document(doc).model))) - known
			self.assertEqual(unknown, set())


class TestSubmit(KgrnTestCase):
	def submit(self, answer, document=None):
		document = document or self.document()
		with patch(POST, return_value=answer) as post:
			return self.provider.submit(document, "key-1"), post, document

	@staticmethod
	def reference(document):
		return f"{document.number}|{str(document.model['issue_date'])[:4]}"

	def test_a_cleared_invoice_is_cleared(self):
		result, post, document = self.submit(sent())

		self.assertEqual(result.status, STATUS_CLEARED)
		self.assertEqual(result.provider_reference, self.reference(document))
		self.assertIn("rec-1", result.raw_response)

		args, kwargs = post.call_args
		self.assertEqual(args[0], "https://uat.kgrn.example/api/v2/external/outbound/invoice")
		self.assertEqual(kwargs["headers"], {"Authorization": "Bearer kgrn_out_token"})
		self.assertEqual(kwargs["json"]["PushState"], "submit")
		self.assertEqual(kwargs["json"]["ReferenceNumber"], document.number)
		self.assertEqual(kwargs["timeout"], 60)

	def test_a_document_not_cleared_yet_is_submitted(self):
		result, _post, _document = self.submit(
			sent(status="submitted", peppol={"status": "PENDING"}, message="Sent")
		)

		self.assertEqual(result.status, STATUS_SUBMITTED)
		self.assertEqual(result.detail, "Sent")

	def test_a_queued_document_is_submitted_not_failed(self):
		result, _post, document = self.submit(
			refused(errorCode="PEPPOL_QUEUED", recordId="rec-2", message="Queued")
		)

		self.assertEqual(result.status, STATUS_SUBMITTED)
		self.assertEqual(result.provider_reference, self.reference(document))

	def test_a_gateway_refusing_the_credentials_is_not_a_refused_invoice(self):
		for status in (401, 403):
			with self.subTest(status=status), self.assertRaises(ServiceProviderError) as raised:
				self.submit(reply(status, message="Unauthorized"))

			self.assertNotIsInstance(raised.exception, ProviderRejectedError)

	def test_a_malformed_part_of_an_answer_is_a_provider_error(self):
		for answer in (
			reply(200, results=[None]),
			reply(200, results=[[]]),
			reply(200, results={"success": True}),
			reply(200, results=[{"success": True, "peppol": "SUCCESS"}]),
		):
			with self.subTest(answer=answer.json()), self.assertRaises(ServiceProviderError):
				self.submit(answer)

	def test_an_answer_that_is_not_an_object_is_a_provider_error(self):
		for body in ([], None, "ok"):
			response = reply(200)
			response.json.return_value = body
			with self.subTest(body=body), self.assertRaises(ServiceProviderError):
				self.submit(response)

	def test_a_document_already_sent_waits_for_its_status(self):
		result, _post, document = self.submit(refused(errorCode="ALREADY_SUBMITTED", recordId="rec-3"))

		self.assertEqual(result.status, STATUS_SUBMITTED)
		self.assertEqual(result.provider_reference, self.reference(document))

	def test_a_bypassed_document_is_cleared(self):
		result, _post, _document = self.submit(
			sent(status="rejected", peppol={"status": "BYPASSED"}, message="Outbound process completed")
		)

		self.assertEqual(result.status, STATUS_CLEARED)
		self.assertIn("nothing to deliver", result.detail)

	def test_a_rule_failure_is_a_refusal_with_the_rules_and_the_advice(self):
		answer = refused(
			errorCode="VALIDATION_FAILED",
			status="draft",
			errors=[
				{
					"rule": "IBR-055-AE",
					"field": "PrecedingInvoiceNumber",
					"message": "Preceding invoice reference is required",
					"fix": "Quote the invoice.",
				}
			],
		)

		with self.assertRaises(ProviderRejectedError) as raised:
			self.submit(answer)

		message = str(raised.exception)
		self.assertIn("IBR-055-AE", message)
		self.assertIn("PrecedingInvoiceNumber", message)
		self.assertIn("Quote the invoice.", message)

	def test_the_access_point_refusing_is_a_refusal(self):
		with self.assertRaises(ProviderRejectedError) as raised:
			self.submit(refused(errorCode="PEPPOL_REJECTED", message="Unknown receiver"))

		self.assertIn("Unknown receiver", str(raised.exception))

	def test_a_request_refused_as_a_whole_is_a_refusal(self):
		with self.assertRaises(ProviderRejectedError):
			self.submit(reply(400, success=False, errorCode="EMPTY_PAYLOAD", message="No invoice"))

	def test_a_token_that_is_wrong_can_be_fixed_and_retried(self):
		for code in ("MISSING_TOKEN", "TOKEN_NOT_FOUND", "TOKEN_REVOKED", "TOKEN_EXPIRED"):
			with self.subTest(code=code), self.assertRaises(ServiceProviderError) as raised:
				self.submit(reply(401, success=False, errorCode=code))

			self.assertNotIsInstance(raised.exception, ProviderRejectedError)

	def test_the_token_store_being_down_is_transient(self):
		with self.assertRaises(ServiceProviderError):
			self.submit(reply(503, success=False, errorCode="AUTH_CHECK_FAILED"))

	def test_throttling_a_server_error_a_timeout_and_a_lost_connection_are_transient(self):
		document = self.document()
		with patch(POST, return_value=reply(429)), self.assertRaises(ServiceProviderLimitExceededError):
			self.provider.submit(document, "key-1")

		with patch(POST, return_value=reply(502)), self.assertRaises(ServiceProviderError):
			self.provider.submit(document, "key-1")

		with patch(POST, side_effect=requests.Timeout()), self.assertRaises(GatewayTimeoutError):
			self.provider.submit(document, "key-1")

		with (
			patch(POST, side_effect=requests.ConnectionError("down")),
			self.assertRaises(ServiceProviderError),
		):
			self.provider.submit(document, "key-1")

	def test_an_answer_that_is_not_json_is_transient(self):
		response = MagicMock(status_code=200)
		response.json.side_effect = ValueError("no json")

		with self.assertRaises(ServiceProviderError):
			self.submit(response)

	def test_the_timeout_can_be_set(self):
		self.provider.config.extra["timeout"] = 15
		_result, post, _document = self.submit(sent())

		self.assertEqual(post.call_args.kwargs["timeout"], 15)


class TestStatus(KgrnTestCase):
	GET = "uae_compliance.uae_compliance.einvoice.asp_clients.kgrn.requests.get"

	def status(self, answer):
		with patch(self.GET, return_value=answer) as get:
			return self.provider.get_status("ACC/SINV-1|2026"), get

	def test_the_report_is_asked_for_by_number_and_year(self):
		_result, get = self.status(reply(200, Invoice={"Status": "SUCCESS"}))

		self.assertEqual(
			get.call_args.args[0],
			"https://uat.kgrn.example/api/v2/external/process/reports/UAE_JSON_Standard_Report",
		)
		self.assertEqual(
			get.call_args.kwargs["params"], {"referencenumber": "ACC/SINV-1", "financialyear": "2026"}
		)

	def test_a_success_and_a_bypass_are_cleared(self):
		for status in ("SUCCESS", "BYPASSED"):
			result, _get = self.status(reply(200, Invoice={"Status": status}))
			self.assertEqual(result.status, STATUS_CLEARED)

	def test_an_error_is_rejected_with_its_message(self):
		result, _get = self.status(
			reply(
				200, Invoice={"Status": "ERROR", "ErrorFrom": "ACCESS_POINT", "ErrorMessage": "No receiver"}
			)
		)

		self.assertEqual(result.status, STATUS_REJECTED)
		self.assertEqual(result.detail, "No receiver")

	def test_a_draft_stays_submitted(self):
		result, _get = self.status(reply(200, Invoice={"Status": "DRAFT"}))

		self.assertEqual(result.status, STATUS_SUBMITTED)

	def test_a_report_that_cannot_be_had_is_transient(self):
		for answer in (
			reply(400, errorCode="BAD_REQUEST", msg="No Requests Exists"),
			reply(401, errorCode="UNAUTHORIZED_ACCESS"),
			reply(200, Invoice={"Status": "NEW"}),
			reply(500, errorCode="SERVER_ERROR"),
		):
			with self.assertRaises(ServiceProviderError):
				self.status(answer)


class TestWhatKgrnCannotDo(KgrnTestCase):
	def test_no_inbound_documents_are_fetched(self):
		self.assertEqual(self.provider.fetch_inbound(), [])


class TestCredentials(KgrnTestCase):
	GET = "uae_compliance.uae_compliance.einvoice.asp_clients.kgrn.requests.get"

	def test_a_token_that_is_known_passes(self):
		with patch(self.GET, return_value=reply(200, entity={"name": "X"})) as get:
			self.provider.validate_credentials()

		self.assertEqual(get.call_args.args[0], "https://uat.kgrn.example/api/v1/external/outbound/whoami")
		self.assertEqual(get.call_args.kwargs["headers"], {"Authorization": "Bearer kgrn_out_token"})

	def test_a_refused_token_fails(self):
		for answer in (reply(401, error="no"), reply(403, errorCode="TOKEN_EXPIRED")):
			with patch(self.GET, return_value=answer), self.assertRaises(ServiceProviderError):
				self.provider.validate_credentials()

	def test_a_lost_connection_fails(self):
		with patch(self.GET, side_effect=requests.Timeout()), self.assertRaises(GatewayTimeoutError):
			self.provider.validate_credentials()

	def registration(self, peppol="0235:1234567890", trn="100123456789003"):
		answer = reply(200, entity={"peppolSenderId": peppol, "trn": trn})
		with patch(self.GET, return_value=answer):
			return self.provider.check_registration()

	def test_a_registration_that_is_the_companys_has_no_problems(self):
		self.assertEqual(self.registration(), [])

	def test_a_different_peppol_id_or_trn_is_a_problem(self):
		problems = self.registration(peppol="0235:1000497394", trn="100010670600001")

		self.assertEqual(len(problems), 2)
		self.assertIn("0235:1000497394", problems[0])
		self.assertIn("100010670600001", problems[1])

	def test_a_refused_token_is_a_problem_and_not_an_error(self):
		with patch(self.GET, return_value=reply(401, errorCode="UNAUTHORIZED_ACCESS")):
			self.assertEqual(self.provider.check_registration(), ["KGRN refused the API token"])
