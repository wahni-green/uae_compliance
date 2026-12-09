"""Creates the information requests and emails the magic links, in bulk and as reminders."""

import secrets

import frappe
from frappe import _
from frappe.utils import add_days, add_to_date, get_url, now_datetime
from frappe.utils.data import cint

from uae_compliance.uae_compliance.party_request.submission import OPEN_STATUSES, split_emails

DOCTYPE = "UAE Party Information Request"
SCOPE_ALL = "All customers"
SCOPE_MISSING = "Customers missing TRN or TIN"
BULK_ROLES = ("System Manager", "Accounts Manager")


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


@frappe.whitelist()
def get_bulk_counts(scope: str) -> dict:
	"""How many customers a bulk send would email, and how many it would skip for want of an email."""
	frappe.only_for(BULK_ROLES)
	return {
		"to_send": len(eligible_customers(scope)),
		"without_email": len(eligible_customers(scope, with_email=False)),
	}


@frappe.whitelist()
def send_bulk(scope: str) -> None:
	frappe.only_for(BULK_ROLES)
	frappe.enqueue(run_bulk, queue="long", scope=scope, user=frappe.session.user)


@frappe.whitelist()
def send_to_customer(customer: str) -> str:
	frappe.has_permission(DOCTYPE, "create", throw=True)
	return RequestSender().send(customer)


def run_bulk(scope: str, user: str) -> None:
	sender = RequestSender()
	sent, failed = 0, []
	for customer in eligible_customers(scope):
		try:
			sender.send(customer)
			sent += 1
		except Exception:
			frappe.db.rollback()
			failed.append(customer)
			frappe.log_error(title=_("Information request failed for {0}").format(customer))
		frappe.db.commit()

	message = _("Information requests sent: {0}.").format(sent)
	if failed:
		message += " " + _("Failed, see the Error Log: {0}.").format(", ".join(failed))

	frappe.publish_realtime("msgprint", message, user=user)


def eligible_customers(scope: str, with_email: bool = True) -> list[str]:
	"""Enabled customers with no open request. `with_email` keeps those the primary contact can reach."""
	busy = frappe.get_all(DOCTYPE, {"status": ["in", OPEN_STATUSES]}, pluck="customer")
	filters = {"disabled": 0}
	if busy:
		filters["name"] = ["not in", busy]

	customers = frappe.get_all(
		"Customer",
		filters=filters,
		or_filters=missing_tax_filters(scope),
		fields=["name", "email_id"],
	)
	return [c.name for c in customers if bool(c.email_id) == with_email]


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
		pluck="name",
	)
	for name in due:
		try:
			sender.remind(frappe.get_doc(DOCTYPE, name))
		except Exception:
			frappe.log_error(title=_("Information request reminder failed for {0}").format(name))
		frappe.db.commit()
