"""Saves the documents a customer uploads on the public form."""

import frappe
from frappe import _

from uae_compliance.uae_compliance.party_request.submission import DOCUMENT_FIELDS

MAX_BYTES = 5 * 1024 * 1024
# Extension and the first bytes a file of that type starts with.
SIGNATURES = {
	"pdf": (b"%PDF",),
	"png": (b"\x89PNG",),
	"jpg": (b"\xff\xd8\xff",),
	"jpeg": (b"\xff\xd8\xff",),
}
LABELS = {
	"trade_licence": "Trade Licence",
	"vat_certificate": "VAT / CT Registration Certificate",
	"address_proof": "Address Proof",
}


class UploadSaver:
	"""Attaches each uploaded file privately to the request and returns its URL by field."""

	def __init__(self, request_doc, files):
		self.request_doc = request_doc
		self.files = files

	def save_all(self) -> dict[str, str]:
		urls = {}
		for fieldname in DOCUMENT_FIELDS:
			upload = self.files.get(fieldname)
			if upload and upload.filename:
				urls[fieldname] = self.save(fieldname, upload)

		return urls

	def save(self, fieldname: str, upload) -> str:
		content = upload.read(MAX_BYTES + 1)
		self.check(fieldname, upload.filename, content)
		file = self.insert_file(fieldname, upload.filename, content)
		return file.file_url

	def insert_file(self, fieldname: str, filename: str, content: bytes):
		try:
			return self.build_file(fieldname, filename, content).insert(ignore_permissions=True)
		except frappe.ValidationError:
			raise
		except Exception:
			# Frappe reads a PDF for scripts, and a damaged one raises a library error.
			frappe.throw(_("{0} could not be read. Upload another file.").format(_(LABELS[fieldname])))

	def build_file(self, fieldname: str, filename: str, content: bytes):
		return frappe.get_doc(
			{
				"doctype": "File",
				"file_name": filename,
				"content": content,
				"is_private": 1,
				"attached_to_doctype": self.request_doc.doctype,
				"attached_to_name": self.request_doc.name,
				"attached_to_field": fieldname,
			}
		)

	def check(self, fieldname: str, filename: str, content: bytes) -> None:
		label = _(LABELS[fieldname])
		extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
		if len(content) > MAX_BYTES:
			frappe.throw(_("{0} must be smaller than 5 MB.").format(label))

		if not content or not content.startswith(SIGNATURES.get(extension, (b"\0\0\0\0",))):
			frappe.throw(_("{0} must be a PDF, PNG or JPG file.").format(label))
