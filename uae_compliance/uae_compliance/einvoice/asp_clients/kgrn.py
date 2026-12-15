"""Adapter for KGRN's outbound API v2 (KGRN's documents are kept locally in `asp/kgrn/`, not committed).

KGRN takes the invoice's fields as JSON in the UAE PINT V2.0 structure, builds and validates the UBL
document itself, and sends it to its Peppol Access Point. Its answer to a send is synchronous.

- One API token per entity, sent as a Bearer token. Settings, in UAE Compliance Settings: Endpoint URL
  (the host, `https://uat.kgrnaudit.com` or `https://live.kgrnaudit.com`) and Client Secret (the token).
  Extra Configuration takes `timeout` in seconds (default 60).
- Our invoice number is KGRN's `ReferenceNumber`, its idempotency key: a send repeated after a lost
  answer updates the same invoice instead of making another.
- KGRN reads an invoice by its number and year, not by its `recordId`, so the provider reference we
  keep is `<number>|<year>`. The `recordId` stays in the stored response.
- `validate_credentials` calls KGRN's whoami and `get_status` reads KGRN's JSON invoice report. KGRN has
  no call to list received invoices (they arrive by webhook), so `fetch_inbound` returns nothing."""

import frappe
import requests
from frappe import _
from frappe.utils import cint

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
from uae_compliance.uae_compliance.einvoice.asp_client import (
	ASPClient,
	OutgoingDocument,
	StatusResult,
	SubmitResult,
)
from uae_compliance.uae_compliance.einvoice.asp_clients import kgrn_mapping as mapping
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.registry import register_provider

SEND_PATH = "/api/v2/external/outbound/invoice"
WHOAMI_PATH = "/api/v1/external/outbound/whoami"
REPORT_PATH = "/api/v2/external/process/reports/UAE_JSON_Standard_Report"
REFERENCE_SEPARATOR = "|"
# Seconds a user waits at most for the check made when the settings are saved.
CHECK_TIMEOUT = 10
# What the Access Point answers when it accepted a document and had no one to deliver it to: a deemed
# supply, whose buyer has no Access Point. KGRN reports it to the FTA and counts it as a success.
PEPPOL_BYPASSED = "BYPASSED"
# The `Status` of the invoice report, and the status each one is for us.
REPORT_STATUS = {
	"SUCCESS": STATUS_CLEARED,
	PEPPOL_BYPASSED: STATUS_CLEARED,
	"ERROR": STATUS_REJECTED,
	"DRAFT": STATUS_SUBMITTED,
}

# The error codes of a result that we treat specially. Any other code, or a result that is not a
# success, is a refusal of the invoice (VALIDATION_FAILED, PEPPOL_REJECTED, MAPPING_FAILED, ...).
QUEUED = "PEPPOL_QUEUED"
ALREADY_SENT = "ALREADY_SUBMITTED"
TOKEN_ERRORS = ("MISSING_TOKEN", "TOKEN_NOT_FOUND", "TOKEN_REVOKED", "TOKEN_EXPIRED")
# Codes of a request that KGRN refused as a whole: something our payload did wrong, not the invoice.
BAD_REQUEST = ("EMPTY_PAYLOAD", "BATCH_TOO_LARGE")


@register_provider
class KgrnASP(ASPClient):
	name = "KGRN"
	required_settings = ("endpoint_url", "client_secret")

	def submit(self, document: OutgoingDocument, idempotency_key: str) -> SubmitResult:
		body = self._post(mapping.invoice_payload(document.model))
		return self._outcome(self._result(body), body, document)

	def get_status(self, provider_reference: str) -> StatusResult:
		"""Read the invoice report. A report that cannot be had yet (no such invoice, or an unexpected
		status) raises a transient error, so the invoice is asked about again at the next poll."""
		number, _separator, year = provider_reference.rpartition(REFERENCE_SEPARATOR)
		response = self._get(REPORT_PATH, {"referencenumber": number, "financialyear": year})
		body = self._body(response)
		self._refused_token(response, body)
		if response.status_code >= 400:
			raise ServiceProviderError(
				_("KGRN could not report on {0}: {1}").format(number, body.get("msg") or response.status_code)
			)

		invoice = _object(body.get("Invoice"))
		status = REPORT_STATUS.get(invoice.get("Status"))
		if not status:
			raise ServiceProviderError(
				_("KGRN reported an unknown status: {0}").format(invoice.get("Status"))
			)

		return StatusResult(
			status=status, detail=invoice.get("ErrorMessage") or "", raw_response=frappe.as_json(body)
		)

	def validate_credentials(self) -> None:
		self._whoami()

	def check_registration(self) -> list[str]:
		"""KGRN takes the seller from the token and refuses an invoice whose seller address is not the
		registered Peppol ID (AE-SELLER-EAS), so the company's TIN has to be that ID."""
		try:
			who = self._whoami(timeout=CHECK_TIMEOUT)
		except ServiceProviderError as e:
			return [str(e)]

		entity = _object(who.get("entity"))
		company = frappe.db.get_value("Company", self.config.company, ["uae_tin", "uae_trn"], as_dict=True)
		problems = []
		registered = (entity.get("peppolSenderId") or "").partition(":")[2]
		if registered and _digits(registered) != _digits(company.uae_tin):
			problems.append(
				_(
					"KGRN has {0} registered as the Peppol ID, but the TIN of {1} is {2}. KGRN refuses invoices from a different seller address."
				).format(entity["peppolSenderId"], self.config.company, company.uae_tin or _("empty"))
			)
		if entity.get("trn") and _digits(entity["trn"]) != _digits(company.uae_trn):
			problems.append(
				_("KGRN has the TRN {0} for this token, but the TRN of {1} is {2}.").format(
					entity["trn"], self.config.company, company.uae_trn or _("empty")
				)
			)
		return problems

	def _whoami(self, timeout: int | None = None) -> dict:
		"""Ask whom the token belongs to. This creates no invoice."""
		response = self._get(WHOAMI_PATH, timeout=timeout)
		body = self._body(response)
		self._refused_token(response, body)
		if response.status_code >= 400:
			raise ServiceProviderError(_("KGRN answered with HTTP {0}").format(response.status_code))

		return body

	# ------------------------------------------------------------------ answers

	@staticmethod
	def _result(body: dict) -> dict:
		"""The result of our one invoice. A request refused as a whole has no results: the body is the
		result."""
		results = body.get("results")
		if not results:
			return body

		if not isinstance(results, list) or not isinstance(results[0], dict):
			raise ServiceProviderError(_("KGRN answered with something unexpected"))

		return results[0]

	def _outcome(self, result: dict, body: dict, document: OutgoingDocument) -> SubmitResult:
		code = result.get("errorCode")
		year = str(document.model["issue_date"])[:4]
		reference = f"{document.number}{REFERENCE_SEPARATOR}{year}"
		raw = frappe.as_json(body)
		if code == ALREADY_SENT:
			# A retry after an answer we never saw. KGRN holds the invoice, but not whether it was delivered
			# (it may still be queued, or refused by the Access Point), so the poll decides.
			return SubmitResult(
				provider_reference=reference,
				status=STATUS_SUBMITTED,
				detail=_("KGRN already holds this invoice; its status is read at the next poll"),
				raw_response=raw,
			)
		if code == QUEUED:
			return SubmitResult(
				provider_reference=reference,
				status=STATUS_SUBMITTED,
				detail=_("The Access Point could not be reached; KGRN retries it"),
				raw_response=raw,
			)
		if code in TOKEN_ERRORS:
			raise ServiceProviderError(_("KGRN refused the API token ({0})").format(code))
		if code == "AUTH_CHECK_FAILED":
			raise ServiceProviderError(_("KGRN could not check the API token; try again later"))
		if code or not result.get("success"):
			raise ProviderRejectedError(mapping.problems(result) or _("KGRN refused the invoice"))

		return self._accepted(result, reference, raw)

	@staticmethod
	def _accepted(result: dict, reference: str, raw: str) -> SubmitResult:
		peppol = _object(result.get("peppol"))
		message = result.get("message") or ""
		# A bypassed document is taken and reported, with nothing to deliver: KGRN treats it as a success.
		if peppol.get("status") == PEPPOL_BYPASSED:
			return SubmitResult(
				provider_reference=reference,
				status=STATUS_CLEARED,
				detail=_("Reported, with nothing to deliver ({0})").format(message),
				raw_response=raw,
			)

		cleared = result.get("status") == "cleared" and peppol.get("status") == "SUCCESS"
		return SubmitResult(
			provider_reference=reference,
			status=STATUS_CLEARED if cleared else STATUS_SUBMITTED,
			detail=message,
			raw_response=raw,
		)

	# ------------------------------------------------------------------ connection

	@property
	def timeout(self) -> int:
		return cint(self.config.extra.get("timeout")) or 60

	def _headers(self) -> dict:
		return {"Authorization": f"Bearer {self.config.client_secret}"}

	def _post(self, payload: dict) -> dict:
		"""The parsed body of a send. Timeouts, throttling and server errors are transient, so they raise
		errors the pipeline retries. Other refusals are in the body, for `_outcome`."""
		response = self._call(requests.post, SEND_PATH, json=payload)
		body = self._body(response)
		# A refusal of the credentials from a gateway has no result in it: it is not a refused invoice.
		self._refused_token(response, body)
		return body

	def _get(self, path: str, params: dict | None = None, timeout: int | None = None):
		return self._call(requests.get, path, params=params, timeout=timeout or self.timeout)

	def _call(self, method, path: str, timeout: int | None = None, **kwargs):
		url = f"{self.config.endpoint_url.rstrip('/')}{path}"
		try:
			return method(url, headers=self._headers(), timeout=timeout or self.timeout, **kwargs)
		except requests.Timeout as e:
			raise GatewayTimeoutError(_("KGRN did not answer in time")) from e
		except requests.ConnectionError as e:
			raise ServiceProviderError(_("Could not reach KGRN: {0}").format(str(e)[:200])) from e

	@staticmethod
	def _refused_token(response, body: dict) -> None:
		if response.status_code in (401, 403) or body.get("errorCode") in TOKEN_ERRORS:
			raise ServiceProviderError(_("KGRN refused the API token"))

	@staticmethod
	def _body(response) -> dict:
		status = response.status_code
		if status == 429:
			raise ServiceProviderLimitExceededError(_("KGRN is rate limiting this token"))

		try:
			body = response.json()
		except ValueError as e:
			raise ServiceProviderError(
				_("KGRN answered with something that is not JSON (HTTP {0})").format(status)
			) from e

		if not isinstance(body, dict):
			raise ServiceProviderError(_("KGRN answered with something unexpected (HTTP {0})").format(status))

		# A 503 with AUTH_CHECK_FAILED is KGRN's token store being down: `_outcome` retries it.
		if status >= 500 and body.get("errorCode") != "AUTH_CHECK_FAILED":
			raise ServiceProviderError(_("KGRN failed with HTTP {0}").format(status))
		if body.get("errorCode") in BAD_REQUEST:
			raise ProviderRejectedError(
				_("KGRN refused the request: {0}").format(body.get("message") or body["errorCode"])
			)

		return body


def _digits(value: str | None) -> str:
	"""A TIN or TRN without the spaces or dashes it may be written with."""
	return "".join(c for c in (value or "") if c.isalnum())


def _object(value) -> dict:
	"""A part of KGRN's answer that is an object, or nothing. Anything else is a malformed answer, which
	is a provider error that is tried again, not an invoice that was refused."""
	if value is None or value == "":
		return {}

	if not isinstance(value, dict):
		raise ServiceProviderError(_("KGRN answered with something unexpected"))

	return value
