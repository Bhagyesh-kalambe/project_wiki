import frappe
from frappe.model.document import Document


class WikiDocumentShare(Document):
	def before_insert(self):
		if not self.shared_by:
			self.shared_by = frappe.session.user
