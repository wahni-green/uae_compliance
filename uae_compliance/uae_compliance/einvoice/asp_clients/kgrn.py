"""Adapter for KGRN's outbound API v2 (documents in `asp/kgrn/`, not committed).

KGRN takes the invoice's fields as JSON in the UAE PINT V2.0 structure, builds and validates the UBL
document itself, and sends it to its Peppol Access Point. Its answer to a send is synchronous.

- One API token per entity, sent as a Bearer token. Settings, in UAE Compliance Settings: Endpoint URL
  (the host, `https://uat.kgrnaudit.com` or `https://live.kgrnaudit.com`) and Client Secret (the token).
  Extra Configuration takes `timeout` in seconds (default 60).
- Our invoice number is KGRN's `ReferenceNumber`, its idempotency key: a send repeated after a lost
  answer updates the same invoice instead of making another.
- Built from the documents alone; not yet run against KGRN's UAT. KGRN documents no call to read a
  status, to check a token or to list received invoices, so `get_status` keeps a document as it was
  sent, `validate_credentials` checks nothing and `fetch_inbound` returns nothing (see Phase 11)."""

import frappe
import requests
from frappe import _
from frappe.utils import cint

from uae_compliance.exceptions import (
	GatewayTimeoutError,
	ServiceProviderError,
	ServiceProviderLimitExceededError,
)
from uae_compliance.uae_compliance.constants.einvoice import STATUS_CLEARED, STATUS_SUBMITTED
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
# What the Access Point answers when it accepted a document and had no one to deliver it to.
PEPPOL_BYPASSED = "BYPASSED"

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
		return self._outcome(self._result(body), body, document.number)

	def get_status(self, provider_reference: str) -> StatusResult:
		"""KGRN documents no call to read a status, so what was sent stays as it is."""
		return StatusResult(
			status=STATUS_SUBMITTED, detail=_("KGRN has no status call; the status is as it was sent")
		)

	# ------------------------------------------------------------------ answers

	@staticmethod
	def _result(body: dict) -> dict:
		"""The result of our one invoice. A request refused as a whole has no results: the body is the
		result."""
		results = body.get("results")
		return results[0] if results else body

	def _outcome(self, result: dict, body: dict, number: str) -> SubmitResult:
		code = result.get("errorCode")
		reference = result.get("recordId") or number
		raw = frappe.as_json(body)
		if code == ALREADY_SENT:
			# Cleared at KGRN already: a retry after an answer we never saw.
			return SubmitResult(
				provider_reference=reference,
				status=STATUS_CLEARED,
				detail=_("KGRN already holds this invoice as sent"),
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
		peppol = result.get("peppol") or {}
		message = result.get("message") or ""
		# A bypassed document was accepted, but KGRN stores it as rejected (open at KGRN): not a failure
		# of ours, and nothing is delivered, so it is not cleared either.
		if peppol.get("status") == PEPPOL_BYPASSED:
			return SubmitResult(
				provider_reference=reference,
				status=STATUS_SUBMITTED,
				detail=_("Accepted by the Access Point with nothing to deliver ({0})").format(message),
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

	def _post(self, payload: dict) -> dict:
		"""The parsed body of a send. Timeouts, throttling and server errors are transient, so they raise
		errors the pipeline retries. Other refusals are in the body, for `_outcome`."""
		url = f"{self.config.endpoint_url.rstrip('/')}{SEND_PATH}"
		headers = {"Authorization": f"Bearer {self.config.client_secret}"}
		try:
			response = requests.post(url, json=payload, headers=headers, timeout=self.timeout)
		except requests.Timeout as e:
			raise GatewayTimeoutError(_("KGRN did not answer in time")) from e
		except requests.ConnectionError as e:
			raise ServiceProviderError(_("Could not reach KGRN: {0}").format(str(e)[:200])) from e

		return self._body(response)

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

		# A 503 with AUTH_CHECK_FAILED is KGRN's token store being down: `_outcome` retries it.
		if status >= 500 and body.get("errorCode") != "AUTH_CHECK_FAILED":
			raise ServiceProviderError(_("KGRN failed with HTTP {0}").format(status))
		if body.get("errorCode") in BAD_REQUEST:
			raise ProviderRejectedError(
				_("KGRN refused the request: {0}").format(body.get("message") or body["errorCode"])
			)

		return body
