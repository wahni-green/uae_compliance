import hashlib
import hmac
import time
from unittest.mock import patch

from frappe.tests.utils import FrappeTestCase

from uae_compliance.uae_compliance.einvoice.asp_client import ProviderConfig
from uae_compliance.uae_compliance.einvoice.exceptions import ProviderRejectedError
from uae_compliance.uae_compliance.einvoice.asp_clients import omega_one_webhook as webhook
from uae_compliance.uae_compliance.einvoice.asp_clients.omega_one import OmegaOneASP
from uae_compliance.uae_compliance.einvoice.asp_clients.test_omega_one import REQUEST, FakeOmega, reply

SECRET = "whsec_test"
URL = "https://site.example/api/method/x?setting=ROW"


def sign(body: bytes, timestamp: int, secret: str = SECRET) -> str:
	digest = hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()
	return f"sha256={digest}"


class TestSignature(FrappeTestCase):
	def test_a_signed_notice_is_accepted(self):
		now = int(time.time())
		self.assertTrue(webhook.valid_signature(SECRET, str(now), sign(b"{}", now), b"{}"))

	def test_a_wrong_secret_or_a_changed_body_is_refused(self):
		now = int(time.time())
		self.assertFalse(webhook.valid_signature(SECRET, str(now), sign(b"{}", now, "other"), b"{}"))
		self.assertFalse(webhook.valid_signature(SECRET, str(now), sign(b"{}", now), b'{"a": 1}'))

	def test_an_old_or_unreadable_timestamp_is_refused(self):
		old = int(time.time()) - 301
		self.assertFalse(webhook.valid_signature(SECRET, str(old), sign(b"{}", old), b"{}"))
		self.assertFalse(webhook.valid_signature(SECRET, "soon", "sha256=x", b"{}"))
		self.assertFalse(webhook.valid_signature(SECRET, None, None, b"{}"))


class TestRegistration(FrappeTestCase):
	def setUp(self):
		self.provider = OmegaOneASP(
			ProviderConfig(
				company="C",
				environment="Sandbox",
				endpoint_url="https://omega.example/api/v1",
				client_secret="k",
			)
		)
		self.test_call = reply({"result": "ok", "message": "Answered 200"})

	def test_a_new_webhook_is_made_and_tested(self):
		fake = FakeOmega(
			{
				("GET", "/webhooks"): reply([]),
				("POST", "/webhooks"): reply({"id": 5, "signingSecret": "whsec_new"}),
				("POST", "/webhooks/5/test"): self.test_call,
			}
		)
		with patch(REQUEST, fake):
			secret, tested = self.provider.register_webhook(URL)

		self.assertEqual(secret, "whsec_new")
		self.assertEqual(tested, "ok: Answered 200")
		sent = fake.calls[1][2]["json"]
		self.assertEqual(sent["url"], URL)
		self.assertIn("document.sent", sent["events"])

	def test_a_webhook_for_the_address_is_reused_with_a_new_secret(self):
		fake = FakeOmega(
			{
				("GET", "/webhooks"): reply([{"id": 5, "url": URL}]),
				("PUT", "/webhooks/5"): reply({"id": 5}),
				("POST", "/webhooks/5/rotate-secret"): reply({"id": 5, "signingSecret": "whsec_new"}),
				("POST", "/webhooks/5/test"): self.test_call,
			}
		)
		with patch(REQUEST, fake):
			secret, _tested = self.provider.register_webhook(URL)

		self.assertEqual(secret, "whsec_new")
		self.assertNotIn("POST /webhooks", fake.paths())

	def test_a_host_omega_has_not_opened_says_so(self):
		fake = FakeOmega(
			{
				("GET", "/webhooks"): reply([]),
				("POST", "/webhooks"): reply(status=422, error={"code": "HOST_NOT_OPEN", "message": "no"}),
			}
		)
		with patch(REQUEST, fake), self.assertRaisesRegex(ProviderRejectedError, "open its host"):
			self.provider.register_webhook(URL)
