import frappe


def execute():
	"""The Legal Registration fields of a Customer now sit in one column, so the second column break
	between them goes."""
	frappe.delete_doc("Custom Field", "Customer-uae_cb_legal_2", ignore_missing=True, force=True)
