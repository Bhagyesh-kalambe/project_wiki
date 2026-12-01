import frappe
from frappe.model.document import Document


class WikiDocumentSuggestion(Document):
	def before_insert(self):
		if not self.suggested_by:
			self.suggested_by = frappe.session.user
