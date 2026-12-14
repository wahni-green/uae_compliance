import frappe

from uae_compliance.uae_compliance.constants.emirates import EMIRATES
from uae_compliance.uae_compliance.party_request.public_form import FormValues, get_open_request
from uae_compliance.uae_compliance.utils.company import UAE

no_cache = 1
sitemap = 0

CUSTOMER_TYPES = ("Company", "Individual", "Partnership")
REGISTRATION_TYPES = ("Trade License", "Emirates ID", "Passport", "Cabinet Decision")


def get_context(context):
	context.no_breadcrumbs = True
	context.title = "Customer Information Form"
	context.uae = UAE
	context.emirates = EMIRATES
	context.customer_types = CUSTOMER_TYPES
	context.registration_types = REGISTRATION_TYPES
	try:
		request = get_open_request(frappe.form_dict.get("request"), frappe.form_dict.get("token"))
	except frappe.PermissionError as error:
		context.error = str(error)
		return

	context.request_name = request.name
	context.token = frappe.form_dict.get("token")
	context.form_values = FormValues(request.customer).get()
	context.countries = frappe.get_all("Country", pluck="name", order_by="name")
