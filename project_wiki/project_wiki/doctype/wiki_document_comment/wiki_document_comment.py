import frappe
from frappe.model.document import Document


class WikiDocumentComment(Document):
	def before_insert(self):
		if not self.comment_by:
			self.comment_by = frappe.session.user
