import frappe
from frappe.model.document import Document


class WikiDocumentSeen(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique("Wiki Document Seen", ["user", "document"], constraint_name="uniq_user_doc_seen")
