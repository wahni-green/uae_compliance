import frappe

from uae_compliance.tests import make_item
from uae_compliance.uae_compliance.einvoice import purchase_draft as draft
from uae_compliance.uae_compliance.einvoice import reconciliation as recon
from uae_compliance.uae_compliance.einvoice.test_reconciliation import ReconciliationTestCase


class TestPurchaseDraft(ReconciliationTestCase):
	def setUp(self):
		super().setUp()
		make_item("_Test Print Item")
		if not frappe.db.exists("Supplier", self.supplier):
			frappe.get_doc({"doctype": "Supplier", "supplier_name": self.supplier}).insert()

		self.items = [{"item_code": "_Test Print Item", "qty": 1, "rate": 1000}]

	def create(self, log, **kwargs):
		name = draft.create_purchase_invoice(log.name, self.supplier, self.items, **kwargs)
		return frappe.get_doc(kwargs.get("document_type", "Purchase Invoice"), name)

	def test_the_draft_takes_its_header_from_the_e_invoice(self):
		log = self.received(number="INV-77")
		doc = self.create(log)

		self.assertEqual(doc.docstatus, 0)
		self.assertEqual(
			(doc.supplier, doc.bill_no, str(doc.bill_date), doc.currency, doc.uae_received_einvoice),
			(self.supplier, "INV-77", self.today, "AED", log.name),
		)
		# Not linked until it is submitted.
		self.assertFalse(self.log_of(log).link_name)

	def test_submitting_the_draft_links_it(self):
		log = self.received()
		doc = self.create(log)
		doc.append("taxes", self.vat_row())
		doc.submit()

		log = self.log_of(log)
		self.assertEqual((log.link_name, log.match_status), (doc.name, "Manual Match"))
		self.assertEqual(
			frappe.db.get_value("Purchase Invoice", doc.name, "uae_reconciliation_status"), "Match Found"
		)

	def test_a_credit_note_makes_a_return_with_negative_quantities(self):
		doc = self.create(self.received(kind="Credit Note", taxable=-1000, tax=-50))

		self.assertEqual(doc.is_return, 1)
		self.assertEqual(doc.items[0].qty, -1)

	def test_a_second_draft_is_refused(self):
		log = self.received()
		self.create(log)

		with self.assertRaises(frappe.ValidationError):
			self.create(log)

	def test_a_cancelled_draft_can_be_replaced(self):
		log = self.received()
		first = self.create(log)
		first.append("taxes", self.vat_row())
		first.submit()
		first.cancel()

		self.assertFalse(self.log_of(log).link_name)
		self.create(log)

	def test_no_draft_for_linked_ignored_or_invalid_e_invoices(self):
		linked = self.received(number="A-1")
		self.invoice(bill_no="A-1")
		self.run_matching()
		ignored = self.received(number="B-1", recon_action="Ignore")
		invalid = self.received(number="C-1", status="Invalid")

		for log in (linked, ignored, invalid):
			with self.assertRaises(frappe.ValidationError):
				draft.get_draft_defaults(log.name)

	def test_items_are_needed(self):
		log = self.received()
		for items in ([], [{"item_code": "_Test Print Item", "qty": 0, "rate": 5}]):
			with self.assertRaises(frappe.ValidationError):
				draft.create_purchase_invoice(log.name, self.supplier, items)

	def test_a_draft_does_not_take_over_a_log_linked_in_the_meantime(self):
		log = self.received()
		doc = self.create(log)
		other = self.invoice(bill_no="OTHER-1")
		recon.link_documents(log.name, other.name)
		doc.append("taxes", self.vat_row())
		doc.submit()

		self.assertEqual(self.log_of(log).link_name, other.name)

	def test_a_receipt_can_be_made_and_the_invoice_of_it_belongs_to_the_e_invoice(self):
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice

		log = self.received()
		receipt = self.create(log, document_type="Purchase Receipt")
		self.assertEqual(receipt.uae_received_einvoice, log.name)
		# The receipt does not stop an invoice, but a second receipt is refused.
		with self.assertRaises(frappe.ValidationError):
			self.create(log, document_type="Purchase Receipt")

		receipt.submit()
		invoice = make_purchase_invoice(receipt.name)
		invoice.insert()
		self.assertEqual(invoice.uae_received_einvoice, log.name)

	def test_a_reference_set_on_the_draft_survives_receipts_without_one(self):
		log = self.received()
		doc = self.create(log)
		doc.items[0].purchase_receipt = "A-RECEIPT-WITHOUT-REFERENCE"
		draft.inherit_from_receipt(doc)

		self.assertEqual(doc.uae_received_einvoice, log.name)

	def test_receipts_of_different_e_invoices_leave_the_invoice_unmatched(self):
		first, second = self.received(), self.received(number="INV-2")
		receipts = [self.create(log, document_type="Purchase Receipt") for log in (first, second)]
		invoice = self.create(first)
		invoice.items = []
		for receipt in receipts:
			invoice.append("items", {"item_code": "_Test Print Item", "qty": 1, "rate": 1000})
			invoice.items[-1].purchase_receipt = receipt.name

		draft.inherit_from_receipt(invoice)

		self.assertFalse(invoice.uae_received_einvoice)

	def test_the_rows_are_linked_to_the_purchase_order(self):
		order = frappe.get_doc(
			{
				"doctype": "Purchase Order",
				"company": self.company,
				"supplier": self.supplier,
				"schedule_date": self.today,
				"items": [{"item_code": "_Test Print Item", "qty": 1, "rate": 1000}],
			}
		).insert()
		order.submit()

		doc = self.create(self.received(), purchase_order=order.name)
		self.assertEqual(
			(doc.items[0].purchase_order, doc.items[0].po_detail), (order.name, order.items[0].name)
		)

		self.items = [{"item_code": "_Test Item", "qty": 1, "rate": 1000}]
		with self.assertRaises(frappe.ValidationError):
			self.create(self.received(number="INV-2"), purchase_order=order.name)

	def test_a_row_linked_by_the_user_takes_that_row_of_a_repeated_item(self):
		order = frappe.get_doc(
			{
				"doctype": "Purchase Order",
				"company": self.company,
				"supplier": self.supplier,
				"schedule_date": self.today,
				"items": [{"item_code": "_Test Print Item", "qty": 1, "rate": 1000}] * 2,
			}
		).insert()
		order.submit()
		self.items = [{**self.items[0], "po_row": order.items[1].name}]

		doc = self.create(self.received(), purchase_order=order.name)
		self.assertEqual(doc.items[0].po_detail, order.items[1].name)

		# The same row cannot be taken twice.
		self.items = [{**self.items[0], "po_row": order.items[1].name}] * 2
		with self.assertRaises(frappe.ValidationError):
			self.create(self.received(number="INV-3"), purchase_order=order.name)

	def test_a_return_is_not_linked_to_a_purchase_order(self):
		log = self.received(kind="Credit Note", taxable=-1000, tax=-50)
		with self.assertRaises(frappe.ValidationError):
			self.create(log, purchase_order="PO-ANY")

	def test_an_invoice_draft_does_not_stop_a_receipt(self):
		log = self.received()
		self.create(log)

		self.assertEqual(draft.get_draft_defaults(log.name)["bill_no"], log.document_number)
		self.create(log, document_type="Purchase Receipt")

	def test_a_price_quoted_for_many_units_is_divided(self):
		xml = (
			'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
			'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
			'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">'
			"<cac:InvoiceLine><cbc:InvoicedQuantity>200</cbc:InvoicedQuantity>"
			"<cbc:LineExtensionAmount>200</cbc:LineExtensionAmount>"
			"<cac:Item><cbc:Name>Bolt</cbc:Name></cac:Item>"
			"<cac:Price><cbc:PriceAmount>100</cbc:PriceAmount><cbc:BaseQuantity>100</cbc:BaseQuantity></cac:Price>"
			"</cac:InvoiceLine></Invoice>"
		)
		lines = draft.get_draft_defaults(self.received(xml=xml).name)["lines"]

		self.assertEqual(lines, [{"description": "Bolt", "qty": 200, "rate": 1, "amount": 200}])

	def test_the_lines_of_the_e_invoice_are_given(self):
		payload = frappe.as_json(
			{
				"document": {
					"InvoiceLine": [
						{
							"InvoiceLine.InvoicedQuantity": {"InvoiceLine.Quantity": "2"},
							"LineExtensionAmount": {"InvoiceLine.InvoiceLineNetAmount": 200},
							"InvoiceLine.LineItem": {
								"InvoiceLine.Name": "Widget",
								"PriceDetails": {"ItemNetPrice": 100},
							},
						}
					]
				}
			}
		)
		lines = draft.get_draft_defaults(self.received(payload=payload).name)["lines"]

		self.assertEqual(lines, [{"description": "Widget", "qty": 2, "rate": 100, "amount": 200}])

	def vat_row(self):
		return {
			"charge_type": "On Net Total",
			"account_head": self.input,
			"description": "VAT",
			"rate": 5,
			"add_deduct_tax": "Add",
			"category": "Total",
		}
