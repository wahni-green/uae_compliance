from frappe.tests.utils import FrappeTestCase

from uae_compliance.uae_compliance.utils.secrets import SecretHeaders


class TestSecretHeaders(FrappeTestCase):
	def test_values_are_never_printed_but_still_sent(self):
		headers = SecretHeaders({"x-auth-token": "s3cr3t", "Content-Type": "application/json"})

		for text in (repr(headers), str(headers), repr({"headers": headers}), f"{headers}"):
			self.assertNotIn("s3cr3t", text)
			self.assertIn("x-auth-token", text)

		self.assertEqual(headers["x-auth-token"], "s3cr3t")
		self.assertEqual(dict(headers)["Content-Type"], "application/json")

	def test_a_traceback_with_variables_does_not_show_them(self):
		from traceback_with_variables import format_exc

		def send(**kwargs):
			raise ValueError("failed")

		try:
			send(headers=SecretHeaders({"x-auth-token": self.value()}))
		except ValueError:
			self.assertNotIn(self.value(), format_exc())

	@staticmethod
	def value() -> str:
		# Not held in a variable of the test, as the traceback would print it.
		return "".join(["s3", "cr3t"])
