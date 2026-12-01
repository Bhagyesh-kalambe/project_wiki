import frappe
from frappe.model.document import Document


class WikiSpace(Document):
	def before_insert(self):
		if not self.created_by_user:
			self.created_by_user = frappe.session.user
		if not self.slug and self.title:
			self.slug = frappe.scrub(self.title).replace("_", "-")
