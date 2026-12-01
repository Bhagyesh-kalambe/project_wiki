import frappe
from frappe.model.document import Document


class WikiProject(Document):
	def after_insert(self):
		# Auto-create a default documentation space for each project
		if not frappe.db.exists("Wiki Space", {"project": self.name, "is_default": 1}):
			frappe.get_doc({
				"doctype": "Wiki Space",
				"title": "General Documentation",
				"project": self.name,
				"slug": "general",
				"icon": "",
				"is_default": 1,
				"description": f"Default documentation space for {self.project_name}",
				"created_by_user": frappe.session.user,
			}).insert(ignore_permissions=True)
