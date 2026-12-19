"""The supplier invoices KGRN delivers to us.

KGRN calls our address with the invoice as the body and the delivery in `X-KGRN-*` headers, and calls it
again if we answer anything but 2xx (a resend from its portal does the same). KGRN signs the call with a
scheme we choose; this one is a token in the `X-Webhook-Token` header, kept as the Webhook Secret of the company row. There is
nothing to register: KGRN staff set the address, the header name and the token for the entity in their portal."""

import hmac
import json

import frappe
from frappe import _
from frappe.utils.password import get_decrypted_password

from uae_compliance.uae_compliance.einvoice.asp_client import InboundDocument
from uae_compliance.uae_compliance.einvoice.asp_clients.kgrn import digits
from uae_compliance.uae_compliance.einvoice.asp_clients.kgrn_inbound_mapping import inbound_model

SETTING = "UAE E-Invoice Company Setting"
PROVIDER = "KGRN"
TEST_EVENT = "erp.webhook.test"
# Not `Authorization`: Frappe takes a Bearer token there for its own OAuth and refuses the call before it
# reaches us. KGRN sends the token in a header of this name (its "API key - header" scheme).
TOKEN_HEADER = "X-Webhook-Token"
HEADERS = (
	"x-kgrn-event",
	"x-kgrn-doc-type",
	"x-kgrn-record-id",
	"x-kgrn-instance-id",
	"x-kgrn-entity-trn",
)


def valid_token(secret: str, token: str | None) -> bool:
	"""The token KGRN sends in `X-Webhook-Token`, compared in constant time."""
	return bool(secret) and hmac.compare_digest(secret.encode(), (token or "").strip().encode())


# Guest on purpose: KGRN has no session. Nothing is logged before the token has been checked against the
# secret of the row the address names.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
def receive(setting: str | None = None):
	"""The address KGRN calls. `setting` is the company row it was made for, which has the token."""
	# Frappe leaves the query string out of the form when the body is JSON, which an invoice is.
	setting = frappe.request.args.get("setting") or setting
	row = frappe.db.get_value(SETTING, setting, ["company", "provider", "enabled"], as_dict=True)
	if not row or row.provider != PROVIDER or not row.enabled:
		# Gone: a delivery for a company that no longer uses KGRN is not coming back.
		frappe.local.response["http_status_code"] = 410
		return {"status": "gone"}

	secret = get_decrypted_password(SETTING, setting, "webhook_secret", raise_exception=False)
	if not valid_token(secret, frappe.get_request_header(TOKEN_HEADER)):
		frappe.local.response["http_status_code"] = 401
		return {"status": "refused"}

	headers = {name: frappe.get_request_header(name) or "" for name in HEADERS}
	if headers["x-kgrn-event"] == TEST_EVENT:
		return {"status": "ok"}

	body = _body(frappe.request.get_data())
	if not body or not headers["x-kgrn-record-id"]:
		frappe.local.response["http_status_code"] = 400
		return {"status": "not an invoice"}

	trn = frappe.db.get_value("Company", row.company, "uae_trn")
	# Compared as the company's check does: a TRN may be stored with spaces or dashes.
	if headers["x-kgrn-entity-trn"] and trn and digits(headers["x-kgrn-entity-trn"]) != digits(trn):
		# Answered with a failure on purpose: KGRN shows it, where a silent 2xx would lose the invoice.
		frappe.local.response["http_status_code"] = 422
		return {"status": _("The delivery is for TRN {0}, not {1}").format(headers["x-kgrn-entity-trn"], trn)}

	# Logged before the answer, not queued: the log is the receipt, and a delivery that was answered with
	# success but lost to a queue or to a settings change meanwhile would never come again.
	handle_delivery(row.company, body, headers)
	return {"status": "ok"}


def _body(raw: bytes) -> dict:
	try:
		body = json.loads(raw)
	except ValueError:
		return {}

	return body if isinstance(body, dict) else {}


def handle_delivery(company: str, body: dict, headers: dict) -> None:
	"""Log the delivered invoice. A delivery logged already (KGRN resends) is left as it is."""
	from uae_compliance.uae_compliance.einvoice.inbound import receive_pushed

	# The request is a Guest's; the scheduler's own fetches run as Administrator too.
	frappe.set_user("Administrator")  # nosemgrep
	receive_pushed(
		company,
		InboundDocument(provider_reference=headers["x-kgrn-record-id"], model=inbound_model(body, headers)),
	)
