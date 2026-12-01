import re
import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import sanitize_html

from project_wiki.permissions import can_manage_shares, is_admin

BASE64_DATA_URI_RE = re.compile(r'src\s*=\s*["\']\s*data:image/[^;]+;base64,', re.IGNORECASE)


def sanitize_wiki_html(html):
	"""Sanitize HTML content and reject oversized inline base64 images."""
	raw = html or ""
	if BASE64_DATA_URI_RE.search(raw):
		frappe.throw(_("Inline base64 images are not allowed. Please upload images using the image uploader."))
	return sanitize_html(raw, always_sanitize=True)


class WikiDocument(Document):
	def validate(self):
		if self.is_personal:
			self.project = None
			self.space = None
		else:
			if not self.project:
				frappe.throw(_("Project is required for non-personal documents."))
			if self.space:
				space_project = frappe.db.get_value("Wiki Space", self.space, "project")
				if not space_project or space_project != self.project:
					frappe.throw(_("Selected documentation space does not belong to this project."))

		if self.parent_document:
			if self.parent_document == self.name:
				frappe.throw(_("A document cannot be its own parent."))
			parent_meta = frappe.db.get_value(
				"Wiki Document",
				self.parent_document,
				["project", "is_personal", "owner_user"],
				as_dict=True,
			)
			if not parent_meta:
				frappe.throw(_("Parent document does not exist."))
			if self.is_personal:
				if not parent_meta.is_personal or parent_meta.owner_user != self.owner_user:
					frappe.throw(_("Parent document must belong to your personal workspace."))
			elif parent_meta.is_personal or parent_meta.project != self.project:
				frappe.throw(_("Parent document must belong to the same project."))

		if self.content:
			self.content = sanitize_wiki_html(self.content)

	def before_insert(self):
		if not self.owner_user or (not is_admin(frappe.session.user) and not getattr(frappe.flags, "in_import", False)):
			self.owner_user = frappe.session.user
		self.last_edited_by = frappe.session.user
		self.version = 1

	def after_insert(self):
		self._create_version_snapshot("Initial version")

	def before_save(self):
		if not self.is_new():
			user = frappe.session.user
			if not is_admin(user) and not getattr(frappe.flags, "in_import", False):
				if self.has_value_changed("owner_user") or self.has_value_changed("is_personal") or self.has_value_changed("project"):
					frappe.throw(_("You cannot change document ownership or project."), frappe.PermissionError)
				if self.has_value_changed("restrict_access") and not can_manage_shares(self, user):
					frappe.throw(_("You do not have permission to change document visibility."), frappe.PermissionError)
			self.last_edited_by = user
			if not self.flags.skip_version_snapshot:
				# Lock document row so concurrent saves serialize version numbering cleanly
				frappe.db.sql(
					"SELECT name FROM `tabWiki Document` WHERE name = %s FOR UPDATE",
					self.name,
				)
				latest = frappe.db.sql(
					"""
					SELECT version_number, title, content
					FROM `tabWiki Document Version`
					WHERE document = %s
					ORDER BY version_number DESC
					LIMIT 1
					FOR UPDATE
					""",
					self.name,
					as_dict=True,
				)
				if latest:
					prev = latest[0]
					same_title = (self.title or "").strip() == (prev.title or "").strip()
					same_content = (self.content or "") == (prev.content or "")
					if same_title and same_content:
						self.flags.skip_version_snapshot = True
						self.flags.no_version_change = True
						return
					self.version = int(prev.version_number or 0) + 1
				else:
					self.version = 1
				self.flags.no_version_change = False

	def on_update(self):
		if not self.flags.in_insert and not self.flags.skip_version_snapshot:
			self._create_version_snapshot(self.flags.get("change_summary") or f"Updated to v{self.version}")

	def _create_version_snapshot(self, summary=None):
		# Store sanitized HTML snapshot without duplicating full ProseMirror AST JSON on every version
		frappe.get_doc({
			"doctype": "Wiki Document Version",
			"document": self.name,
			"version_number": self.version or 1,
			"title": self.title,
			"content": self.content or "",
			"content_json": None,
			"edited_by": frappe.session.user,
			"change_summary": summary or "",
		}).insert(ignore_permissions=True)
