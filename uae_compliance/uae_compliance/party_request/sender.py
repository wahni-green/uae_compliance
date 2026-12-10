"""Creates the information requests and emails the magic links, in bulk and as reminders."""

import secrets

import frappe
from frappe import _
from frappe.utils import add_days, add_to_date, get_url, now_datetime, today
from frappe.utils.data import cint

from uae_compliance.uae_compliance.party_request.submission import OPEN_STATUSES, split_emails

DOCTYPE = "UAE Party Information Request"
SCOPE_ALL = "All customers"
SCOPE_MISSING = "Customers missing TRN or TIN"
BULK_ROLES = ("System Manager", "Accounts Manager")
CHUNK_SIZE = 500


class RequestSender:
	"""Sends one customer a link to the public form."""

	def send(self, customer: str) -> str:
		"""Emails the customer a link and returns the request. Throws when nothing can be sent."""
		recipients = get_recipients(customer)
		if not recipients:
			frappe.throw(
				_("Customer {0} has no email address in the primary contact.").format(frappe.bold(customer))
			)

		if frappe.db.exists(DOCTYPE, {"customer": customer, "status": ["in", OPEN_STATUSES]}):
			frappe.throw(
				_("Customer {0} already has an open information request.").format(frappe.bold(customer))
			)

		token = secrets.token_urlsafe(32)
		request = self.create(customer, recipients, token)
		self.mail(request, token)
		return request.name

	def remind(self, request) -> None:
		self.mail(request, request.get_password("token"), reminder=True)
		request.db_set("reminders_sent", cint(request.reminders_sent) + 1)

	def create(self, customer, recipients, token):
		validity = cint(get_setting("info_request_validity_days"))
		return frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"customer": customer,
				"recipient_email": "; ".join(recipients),
				"token": token,
				"expires_on": add_days(now_datetime(), validity),
				"sent_on": now_datetime(),
			}
		).insert(ignore_permissions=True)

	def mail(self, request, token: str, reminder: bool = False) -> None:
		customer_name = frappe.db.get_value("Customer", request.customer, "customer_name")
		frappe.sendmail(
			recipients=split_emails(request.recipient_email),
			subject=_("Please complete your customer information form"),
			template="uae_party_information_request",
			args={
				"customer_name": customer_name,
				"link": form_link(request.name, token),
				"expires_on": frappe.utils.format_datetime(request.expires_on),
				"reminder": reminder,
			},
			reference_doctype=DOCTYPE,
			reference_name=request.name,
		)
		request.db_set("last_sent_on", now_datetime())

	def mail_with_template(
		self,
		request,
		token: str,
		email_template: str,
		subject: str | None = None,
		sender: str | None = None,
		cc: list[str] | None = None,
	) -> None:
		"""Like mail(), but renders a user-chosen Email Template instead of the fixed file template."""
		template = frappe.get_doc("Email Template", email_template)
		context = {
			"customer_name": frappe.db.get_value("Customer", request.customer, "customer_name"),
			"link": form_link(request.name, token),
			"expires_on": frappe.utils.format_datetime(request.expires_on),
		}
		rendered = template.get_formatted_email(context)
		frappe.sendmail(
			recipients=split_emails(request.recipient_email),
			cc=cc,
			sender=sender,
			subject=subject or rendered["subject"],
			message=rendered["message"],
			reference_doctype=DOCTYPE,
			reference_name=request.name,
		)
		request.db_set("last_sent_on", now_datetime())


@frappe.whitelist()
def get_bulk_counts(scope: str) -> dict:
	"""How many customers a bulk send would email, and how many it would skip for want of an email."""
	frappe.only_for(BULK_ROLES)
	emails = [row.email_id for row in customer_rows(scope)]
	to_send = sum(1 for email in emails if email)
	return {"to_send": to_send, "without_email": len(emails) - to_send, "daily_room": remaining_today()}


@frappe.whitelist()
def send_bulk(scope: str) -> None:
	frappe.only_for(BULK_ROLES)
	total = len(eligible_customers(scope))
	frappe.enqueue(run_bulk, queue="long", scope=scope, user=frappe.session.user, total=total)


@frappe.whitelist()
def send_to_customer(customer: str) -> str:
	frappe.has_permission(DOCTYPE, "create", throw=True)
	return RequestSender().send(customer)


def run_bulk(scope: str, user: str, total: int, done: int = 0, failed: list | None = None) -> None:
	"""Sends one chunk, then queues the next, so no job runs long enough to be killed. A customer that
	failed is left out of the later chunks, which would else meet it again."""
	failed = failed or []
	room = remaining_today()
	size = CHUNK_SIZE if room is None else min(CHUNK_SIZE, room)
	sender = RequestSender()
	# A limit of 0 means no limit to the query, so a full day sends no chunk at all.
	customers = eligible_customers(scope, skip=failed, limit=size) if size else []
	for customer in customers:
		try:
			sender.send(customer)
			done += 1
		except Exception:
			frappe.db.rollback()
			failed.append(customer)
			frappe.log_error(title=_("Information request failed for {0}").format(customer))
		frappe.db.commit()

	left = eligible_customers(scope, skip=failed)
	if left and remaining_today() != 0:
		frappe.publish_realtime(
			"progress",
			{
				"percent": done * 100 / max(total, 1),
				"title": _("Sending information requests"),
				"description": _("{0} of {1} sent").format(done, total),
			},
			user=user,
		)
		frappe.enqueue(run_bulk, queue="long", scope=scope, user=user, total=total, done=done, failed=failed)
		return

	frappe.publish_realtime("msgprint", bulk_summary(done, left, failed), user=user)


def bulk_summary(done: int, left: list, failed: list) -> str:
	message = _("Information requests sent: {0}.").format(done)
	if left:
		message += " " + _(
			"The daily email limit was reached. {0} customers are still to be sent: run the action again tomorrow."
		).format(len(left))

	if failed:
		message += " " + _("Failed, see the Error Log: {0}.").format(", ".join(failed))

	return message


def remaining_today() -> int | None:
	"""How many more emails the daily limit allows today, or None when there is no limit."""
	limit = cint(get_setting("info_request_daily_limit"))
	if not limit:
		return None

	sent = frappe.db.count(DOCTYPE, {"last_sent_on": [">=", today()]})
	return max(limit - sent, 0)


def eligible_customers(scope: str, skip: list | tuple = (), limit: int | None = None) -> list[str]:
	"""Enabled customers with no open request, whose primary contact has an email."""
	rows = customer_rows(scope, skip=skip, limit=limit, with_email=True)
	return [row.name for row in rows]


def customer_rows(scope: str, skip=(), limit=None, with_email: bool | None = None) -> list:
	"""Enabled customers with no open request. `with_email` keeps only those that have (True) or lack
	(False) an email in the primary contact."""
	busy = frappe.get_all(DOCTYPE, {"status": ["in", OPEN_STATUSES]}, pluck="customer")
	excluded = [*busy, *skip]
	filters = {"disabled": 0}
	if excluded:
		filters["name"] = ["not in", excluded]

	if with_email is not None:
		filters["email_id"] = ["is", "set" if with_email else "not set"]

	return frappe.get_all(
		"Customer",
		filters=filters,
		or_filters=missing_tax_filters(scope),
		fields=["name", "email_id"],
		order_by="creation",
		limit_page_length=limit or 0,
	)


def missing_tax_filters(scope: str) -> list:
	if scope == SCOPE_ALL:
		return []

	if scope == SCOPE_MISSING:
		return [["uae_trn", "is", "not set"], ["uae_tin", "is", "not set"]]

	frappe.throw(_("Unknown scope {0}.").format(scope))


def get_recipients(customer: str) -> list[str]:
	return split_emails(frappe.db.get_value("Customer", customer, "email_id"))


def get_setting(fieldname: str):
	"""A single doctype stores no default until it is saved, so an untouched setting reads its default."""
	value = frappe.get_cached_doc("UAE Compliance Settings").get(fieldname)
	if value is None:
		value = frappe.get_meta("UAE Compliance Settings").get_field(fieldname).default

	return value


def form_link(request: str, token: str) -> str:
	return get_url(f"/party-info?request={request}&token={token}")


def process_daily() -> None:
	"""Closes the links that ran out and sends the reminders that are due."""
	frappe.db.set_value(
		DOCTYPE,
		{"status": "Sent", "expires_on": ["<", now_datetime()]},
		"status",
		"Expired",
	)
	if cint(get_setting("info_request_max_reminders")):
		send_due_reminders()


def send_due_reminders() -> None:
	room = remaining_today()
	if room == 0:
		return

	sender = RequestSender()
	due = frappe.get_all(
		DOCTYPE,
		{
			"status": "Sent",
			"reminders_sent": ["<", cint(get_setting("info_request_max_reminders"))],
			"last_sent_on": [
				"<=",
				add_to_date(now_datetime(), days=-cint(get_setting("info_request_reminder_days"))),
			],
		},
		order_by="last_sent_on",
		limit_page_length=room or 0,
		pluck="name",
	)
	for name in due:
		try:
			sender.remind(frappe.get_doc(DOCTYPE, name))
		except Exception:
			frappe.log_error(title=_("Information request reminder failed for {0}").format(name))
		frappe.db.commit()
