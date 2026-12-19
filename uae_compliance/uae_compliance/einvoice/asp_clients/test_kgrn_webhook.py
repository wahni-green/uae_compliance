import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from uae_compliance.uae_compliance.constants.einvoice import DIRECTION_INBOUND, STATUS_DELIVERED
from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument
from uae_compliance.uae_compliance.einvoice.asp_clients import kgrn_webhook as webhook
from uae_compliance.uae_compliance.einvoice.asp_clients.kgrn_inbound_mapping import inbound_model
from uae_compliance.uae_compliance.einvoice.test_pipeline import PipelineTestCase

TOKEN = "kgrn_in_token"
HEADERS = {
	"x-kgrn-event": "ap.invoice.received",
	"x-kgrn-doc-type": "INVOICE",
	"x-kgrn-record-id": "rec-1",
	"x-kgrn-instance-id": "KGRN-20260924-1",
	"x-kgrn-entity-trn": "101010101100003",
}


def body(**changes):
	"""A delivered invoice: the fields the mapping reads, in KGRN's structure."""
	return {
		"InvoiceID": "BH-SB-1",
		"IssueDate": "2026-07-15",
		"InvoiceTypeCode": "380",
		"DocumentCurrencyCode": "AED",
		"AccountingSupplierParty": {
			"AccountingSupplierParty.EndpointID": {
				"AccountingSupplierParty.SellerElectronicAddress": "0235:1555555555"
			},
			"AccountingSupplierParty.TaxID": {"SellerTaxidentifier": "100000000000003"},
			"AccountingSupplierParty.PartyLegalEntity": {
				"AccountingSupplierParty.RegistrationName": "Supplier LLC"
			},
		},
		"AccountingCustomerParty": {
			"EndpointID": {"BuyerElectronicAddress": "0235:1234567890"},
			"PartyTaxScheme": {"BuyerTaxID": "101010101100003"},
		},
		"LegalMonetaryTotal": {
			"LegalMonetaryTotal.TaxExclusiveAmount.InvoiceLineAmount": 100,
			"LegalMonetaryTotal.PayableAmount.InvoiceLineAmount": 105,
			"LegalMonetaryTotal.TotalTaxAmount.InvoiceLineAmount": 5,
		},
		"InvoiceLine": [{}, {}],
		**changes,
	}


class TestInboundMapping(FrappeTestCase):
	def test_an_invoice_becomes_the_model_the_log_reads(self):
		model = inbound_model(body(), HEADERS)

		self.assertEqual(model["kind"], "Invoice")
		self.assertEqual(model["number"], "BH-SB-1")
		self.assertEqual(model["uuid"], "KGRN-20260924-1")
		self.assertEqual(model["seller_tin"], "1555555555")
		self.assertEqual(model["seller_trn"], "100000000000003")
		self.assertEqual(model["seller_name"], "Supplier LLC")
		self.assertEqual(model["buyer_tin"], "1234567890")
		self.assertEqual(model["buyer_trn"], "101010101100003")
		self.assertEqual((model["taxable"], model["tax_total"], model["payable"]), (100, 5, 105))
		self.assertEqual(model["lines"], 2)
		self.assertEqual(model["document"]["InvoiceID"], "BH-SB-1")

	def test_a_credit_note_is_known_by_the_header_or_else_the_type_code(self):
		credit = {**HEADERS, "x-kgrn-doc-type": "CREDIT_NOTE"}
		self.assertEqual(inbound_model(body(), credit)["kind"], "CreditNote")

		bare = {key: value for key, value in HEADERS.items() if key != "x-kgrn-doc-type"}
		self.assertEqual(inbound_model(body(InvoiceTypeCode="381"), bare)["kind"], "CreditNote")
		self.assertEqual(inbound_model(body(InvoiceTypeCode="380"), bare)["kind"], "Invoice")

	def test_empty_blocks_and_fields_are_read_as_nothing(self):
		model = inbound_model({"AccountingSupplierParty": {}, "InvoiceLine": []}, {})

		self.assertEqual(
			(model["number"], model["seller_tin"], model["payable"], model["lines"]), ("", "", 0, 0)
		)


class TestToken(FrappeTestCase):
	def test_only_the_token_is_accepted(self):
		self.assertTrue(webhook.valid_token(TOKEN, TOKEN))
		self.assertFalse(webhook.valid_token(TOKEN, "other"))
		self.assertFalse(webhook.valid_token(TOKEN, TOKEN.upper()))
		self.assertFalse(webhook.valid_token(TOKEN, None))

	def test_a_row_with_no_token_accepts_nothing(self):
		self.assertFalse(webhook.valid_token("", ""))
		self.assertFalse(webhook.valid_token(None, None))


class TestReceiver(FrappeTestCase):
	"""`receive` with the request, the settings row and the logging replaced: what matters is the answer
	and what it logs."""

	def call(self, row="enabled", headers=None, raw=None, token=TOKEN, trn="101010101100003", query=None):
		query = {"setting": "ROW"} if query is None else query
		rows = {
			"enabled": frappe._dict(company="C", provider="KGRN", enabled=1),
			"disabled": frappe._dict(company="C", provider="KGRN", enabled=0),
			"other": frappe._dict(company="C", provider="Omega One", enabled=1),
			"none": None,
		}
		raw = json.dumps(body()).encode() if raw is None else raw
		sent = {**HEADERS, **(headers or {}), "X-Webhook-Token": token}
		frappe.local.response = frappe._dict()
		with (
			patch.object(webhook.frappe.db, "get_value", side_effect=[rows[row], trn]) as lookup,
			patch.object(webhook, "get_decrypted_password", return_value=TOKEN),
			patch.object(webhook.frappe, "request", MagicMock(get_data=lambda: raw, args=query), create=True),
			patch.object(webhook.frappe, "get_request_header", lambda name: sent.get(name)),
			patch.object(webhook, "handle_delivery") as handle,
		):
			self.queued = handle
			self.lookup = lookup
			self.answer = webhook.receive()

		return self.answer

	def test_a_delivery_is_logged_before_it_is_answered(self):
		self.call()

		self.assertEqual(self.answer, {"status": "ok"})
		company, delivered, headers = self.queued.call_args.args
		self.assertEqual(company, "C")
		self.assertEqual(delivered["InvoiceID"], "BH-SB-1")
		self.assertEqual(headers["x-kgrn-record-id"], "rec-1")

	def test_a_test_call_is_answered_and_logs_nothing(self):
		self.call(headers={"x-kgrn-event": "erp.webhook.test"}, raw=b"{}")

		self.assertEqual(self.answer, {"status": "ok"})
		self.queued.assert_not_called()

	def test_a_wrong_token_is_refused(self):
		self.call(token="other")

		self.assertEqual(self.answer, {"status": "refused"})
		self.assertEqual(frappe.local.response["http_status_code"], 401)
		self.queued.assert_not_called()

	def test_a_row_that_is_disabled_gone_or_another_provider_answers_410(self):
		for row in ("disabled", "other", "none"):
			self.call(row=row)

			self.assertEqual(self.answer, {"status": "gone"}, row)
			self.assertEqual(frappe.local.response["http_status_code"], 410, row)
			self.queued.assert_not_called()

	def test_a_body_that_is_not_an_invoice_is_a_bad_request(self):
		for raw in (b"nope", b"[]", b"{}"):
			self.call(raw=raw)

			self.assertEqual(frappe.local.response["http_status_code"], 400, raw)
			self.queued.assert_not_called()

	def test_a_delivery_without_a_record_id_is_a_bad_request(self):
		self.call(headers={"x-kgrn-record-id": ""})

		self.assertEqual(frappe.local.response["http_status_code"], 400)
		self.queued.assert_not_called()

	def test_the_row_is_read_from_the_query_string_as_the_form_has_none_for_a_json_body(self):
		self.call(query={"setting": "FROM-QUERY"})

		self.assertEqual(self.lookup.call_args_list[0].args[1], "FROM-QUERY")
		self.assertEqual(self.answer, {"status": "ok"})

	def test_a_trn_written_with_dashes_is_the_same_entity(self):
		self.call(trn="1010-1010-1100003")

		self.assertEqual(self.answer, {"status": "ok"})
		self.queued.assert_called_once()

	def test_a_delivery_for_another_entity_fails_so_that_kgrn_shows_it(self):
		self.call(trn="100000000000999")

		self.assertEqual(frappe.local.response["http_status_code"], 422)
		self.queued.assert_not_called()


class TestDelivery(PipelineTestCase):
	def setUp(self):
		super().setUp()
		# The delivery commits, which would keep its rows between tests.
		patcher = patch("uae_compliance.uae_compliance.einvoice.inbound.frappe.db.commit")
		patcher.start()
		self.addCleanup(patcher.stop)

	def delivery(self, record="rec-1", **changes):
		buyer = {
			"EndpointID": {"BuyerElectronicAddress": frappe.db.get_value("Company", self.company, "uae_tin")},
			"PartyTaxScheme": {"BuyerTaxID": frappe.db.get_value("Company", self.company, "uae_trn")},
		}
		with patch.object(webhook.frappe, "set_user"):
			webhook.handle_delivery(
				self.company,
				body(AccountingCustomerParty=buyer, **changes),
				{**HEADERS, "x-kgrn-record-id": record},
			)

	def logs(self, reference):
		return frappe.get_all(
			"UAE E-Invoice Log",
			filters={
				"company": self.company,
				"direction": DIRECTION_INBOUND,
				"provider_reference": reference,
			},
			fields=["provider_reference", "document_number", "party_name", "total_amount", "status"],
		)

	def test_a_delivered_invoice_is_logged_once(self):
		self.delivery()
		self.delivery()  # KGRN resends

		(log,) = self.logs("rec-1")
		self.assertEqual(log.provider_reference, "rec-1")
		self.assertEqual(log.document_number, "BH-SB-1")
		self.assertEqual(log.party_name, "Supplier LLC")
		self.assertEqual(log.total_amount, 105)
		self.assertEqual(log.status, STATUS_DELIVERED)

	def test_the_whole_invoice_is_kept_in_the_log(self):
		self.delivery("rec-2")

		payload = frappe.db.get_value(
			"UAE E-Invoice Log", {"company": self.company, "provider_reference": "rec-2"}, "payload"
		)
		self.assertEqual(json.loads(payload)["document"]["InvoiceID"], "BH-SB-1")

	def test_a_company_that_is_not_enabled_logs_nothing(self):
		from uae_compliance.uae_compliance.einvoice.inbound import receive_pushed

		with patch("uae_compliance.uae_compliance.einvoice.inbound.get_company_setting", return_value=None):
			self.assertFalse(receive_pushed(self.company, InboundDocument("rec-9", model={})))

		self.assertEqual(self.logs("rec-9"), [])
