"""Fetches a batch of customers by territory/group, reading zen_it's Email Details child table for
recipients, and emails them an information-request link using a user-chosen Email Template."""

import secrets

import frappe
from frappe import _
from frappe.model.document import Document

from uae_compliance.uae_compliance.party_request.sender import (
	BULK_ROLES,
	CHUNK_SIZE,
	DOCTYPE,
	RequestSender,
	remaining_today,
)
from uae_compliance.uae_compliance.party_request.submission import OPEN_STATUSES, split_emails


class UAEBulkInformationRequest(Document):
	@frappe.whitelist()
	def fetch_customers(self) -> dict:
		frappe.only_for(BULK_ROLES)
		if self.status not in ("Draft", "Fetched"):
			frappe.throw(_("Emails were already sent. Create a new request to fetch again."))

		self.set("customers", [])
		busy = set(frappe.get_all(DOCTYPE, {"status": ["in", OPEN_STATUSES]}, pluck="customer"))
		skipped_no_email = 0
		already_open = 0
		for row in matching_customers(self.territory, self.customer_group):
			to_email = email_details_for(row.name)
			if not to_email:
				skipped_no_email += 1
				continue

			if row.name in busy:
				already_open += 1

			self.append(
				"customers",
				{"customer": row.name, "customer_name": row.customer_name, "to_email": to_email},
			)

		self.status = "Fetched"
		self.save()
		return {
			"fetched": len(self.customers),
			"skipped_no_email": skipped_no_email,
			"already_open": already_open,
		}

	@frappe.whitelist()
	def send_emails(self) -> None:
		"""Starts the campaign, or resumes it the next day if the daily email limit paused it."""
		frappe.only_for(BULK_ROLES)
		if self.status not in ("Fetched", "Sending"):
			frappe.throw(_("Fetch the customers first."))
		if not self.email_template:
			frappe.throw(_("Set an Email Template first."))
		if not any(row.status == "Pending" for row in self.customers):
			frappe.throw(_("There is nobody left to send to."))

		self.status = "Sending"
		self.save()
		frappe.enqueue(run_campaign, queue="long", campaign=self.name, user=frappe.session.user)


def matching_customers(territory: str | None, customer_group: str | None) -> list:
	"""Enabled customers, filtered by territory/customer group when set. Customers with an open
	request are still included here; send_to_row() is what actually skips them at send time."""
	filters = {"disabled": 0}
	if territory:
		filters["territory"] = territory
	if customer_group:
		filters["customer_group"] = customer_group

	return frappe.get_all("Customer", filters=filters, fields=["name", "customer_name"], order_by="creation")


def email_details_for(customer: str) -> str:
	"""zen_it stores a customer's emails in a custom 'Email Details' child table, not a Contact."""
	rows = frappe.get_all("Email Details", filters={"parent": customer, "parenttype": "Customer"}, pluck="to")
	to_emails = dict.fromkeys(email for value in rows for email in split_emails(value))
	return "; ".join(to_emails)


def run_campaign(campaign: str, user: str) -> None:
	"""Sends one chunk of the campaign, then queues the next, so no job runs long enough to be killed."""
	doc = frappe.get_doc("UAE Bulk Information Request", campaign)
	room = remaining_today()
	size = CHUNK_SIZE if room is None else min(CHUNK_SIZE, room)
	sender_email = frappe.db.get_value("Email Account", doc.sender, "email_id") if doc.sender else None
	sender = RequestSender()

	pending = [row for row in doc.customers if row.status == "Pending"]
	# A limit of 0 means no limit to the query, so a full day sends no chunk at all.
	for row in pending[:size] if size else []:
		try:
			send_to_row(sender, doc, row, sender_email)
		except Exception:
			frappe.db.rollback()
			row.status = "Failed"
			frappe.log_error(title=_("Bulk information request failed for {0}").format(row.customer))
		frappe.db.commit()

	doc.save()
	left = [row for row in doc.customers if row.status == "Pending"]
	if left:
		if remaining_today() != 0:
			frappe.publish_realtime(
				"progress",
				{
					"percent": (len(doc.customers) - len(left)) * 100 / max(len(doc.customers), 1),
					"title": _("Sending information requests"),
					"description": _("{0} of {1} sent").format(len(doc.customers) - len(left), len(doc.customers)),
				},
				user=user,
			)
			frappe.enqueue(run_campaign, queue="long", campaign=campaign, user=user)
		else:
			# Status stays "Sending": it is a paused, resumable state, not a final one.
			frappe.publish_realtime(
				"msgprint",
				_(
					"The daily email limit was reached. {0} customers are still to be sent: "
					"click Send Emails again tomorrow."
				).format(len(left)),
				user=user,
			)
		return

	doc.status = "Completed"
	doc.total_sent = sum(1 for row in doc.customers if row.status == "Sent")
	doc.total_failed = sum(1 for row in doc.customers if row.status == "Failed")
	doc.save()
	frappe.publish_realtime(
		"msgprint",
		_("Information requests sent: {0}. Failed: {1}.").format(doc.total_sent, doc.total_failed),
		user=user,
	)


def send_to_row(sender: RequestSender, doc, row, sender_email: str | None) -> None:
	token = secrets.token_urlsafe(32)
	request = sender.create(row.customer, split_emails(row.to_email), token)
	sender.mail_with_template(
		request,
		token,
		doc.email_template,
		subject=doc.subject,
		sender=sender_email,
		cc=split_emails(doc.cc),
	)
	row.status = "Sent"
	row.request = request.name
