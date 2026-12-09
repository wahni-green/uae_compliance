import frappe
from frappe import _
from frappe.model.document import Document

from uae_compliance.uae_compliance.party_request.approval import RequestApproval
from uae_compliance.uae_compliance.party_request.submission import SubmissionValidator


class UAEPartyInformationRequest(Document):
	def validate(self):
		# A reviewer edits a submitted request, so it is checked again on every save.
		if self.status == "Submitted":
			self.validate_submission()

	def validate_submission(self) -> None:
		SubmissionValidator(self).run()

	def require_documents(self) -> None:
		"""A trade licence is not asked of an individual, a VAT certificate only of a TRN holder."""
		needed = {"address_proof": _("Address Proof")}
		if self.customer_type != "Individual":
			needed["trade_licence"] = _("Trade Licence")

		if self.trn:
			needed["vat_certificate"] = _("VAT / CT Registration Certificate")

		for fieldname, label in needed.items():
			if not self.get(fieldname):
				frappe.throw(_("{0} is required.").format(label), title=_("Missing Document"))

	@frappe.whitelist()
	def approve(self) -> None:
		self.check_under_review()
		self.check_permission("write")
		RequestApproval(self).run()
		self.db_set("status", "Approved")

	@frappe.whitelist()
	def reject(self, reason: str) -> None:
		self.check_under_review()
		self.check_permission("write")
		if not reason:
			frappe.throw(_("Enter the reason for the rejection."))

		self.db_set({"status": "Rejected", "rejection_reason": reason})

	def check_under_review(self) -> None:
		if self.status != "Submitted":
			frappe.throw(_("Only a submitted request can be reviewed."))
