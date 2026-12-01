import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


CUSTOM_FIELDS = {
	"User": [
		{
			"fieldname": "pw_section",
			"fieldtype": "Section Break",
			"label": "Project Wiki",
			"insert_after": "desk_settings",
			"collapsible": 1,
		},
		{
			"fieldname": "pw_employee_id",
			"fieldtype": "Int",
			"label": "PW Employee ID",
			"insert_after": "pw_section",
			"unique": 0,
			"search_index": 1,
			"read_only": 1,
		},
		{
			"fieldname": "pw_external_user_id",
			"fieldtype": "Data",
			"label": "PW External User ID",
			"insert_after": "pw_employee_id",
			"read_only": 1,
		},
		{
			"fieldname": "pw_designation",
			"fieldtype": "Data",
			"label": "PW Designation",
			"insert_after": "pw_external_user_id",
			"read_only": 1,
		},
	]
}


def after_install():
	setup_custom_fields()
	ensure_default_sso_settings()
	ensure_desk_ready()
	ensure_website_branding()
	ensure_database_indexes()


def after_migrate():
	setup_custom_fields()
	ensure_default_sso_settings()
	ensure_desk_ready()
	ensure_website_branding()
	ensure_database_indexes()


def ensure_website_branding():
	if frappe.db.get_single_value("Website Settings", "app_name") in (None, "", "Frappe"):
		frappe.db.set_single_value("Website Settings", "app_name", "Wiki")


def ensure_desk_ready():
	if frappe.db.get_default("desktop:home_page") in (None, "", "setup-wizard"):
		frappe.db.set_default("desktop:home_page", "workspace")
	if not frappe.db.get_single_value("System Settings", "setup_complete"):
		frappe.db.set_single_value("System Settings", "setup_complete", 1)


def setup_custom_fields():
	create_custom_fields(CUSTOM_FIELDS, update=True)


def ensure_default_sso_settings():
	if not frappe.db.exists("Wiki SSO Settings", "Wiki SSO Settings"):
		doc = frappe.get_doc({"doctype": "Wiki SSO Settings", "enabled": 0})
		doc.insert(ignore_permissions=True)


def ensure_database_indexes():
	"""Create composite database indexes for hot multi-user queries and concurrency constraints."""
	indexes = [
		("tabWiki Project Member", "idx_pw_wpm_user_inv_proj", ["user", "still_involved", "project"], False),
		("tabWiki Project Member", "idx_pw_wpm_proj_inv_lvl", ["project", "still_involved", "wiki_access_level"], False),
		("tabWiki Document", "idx_pw_wd_proj_pers_pub", ["project", "is_personal", "is_published"], False),
		("tabWiki Document", "idx_pw_wd_pers_owner", ["is_personal", "owner_user"], False),
		("tabWiki Document Share", "uq_pw_wds_doc_user", ["document", "shared_with"], True),
		("tabWiki Document Share", "idx_pw_wds_user_active", ["shared_with", "is_active"], False),
		("tabWiki Document Version", "uq_pw_wdv_doc_ver", ["document", "version_number"], True),
		("tabWiki Space", "idx_pw_ws_proj_def", ["project", "is_default"], False),
		("tabWiki Document Comment", "idx_pw_wdc_doc_mod", ["document", "modified"], False),
		("tabWiki Document Suggestion", "idx_pw_wdsug_doc_mod", ["document", "modified"], False),
		("tabWiki Notification", "idx_pw_wn_rec_read_mod", ["recipient", "is_read", "modified"], False),
		("tabWiki Notification", "idx_pw_wn_rec_mod", ["recipient", "modified"], False),
	]

	for table, idx_name, cols, unique in indexes:
		doctype_name = table[3:] if table.startswith("tab") else table
		if not frappe.db.table_exists(doctype_name):
			continue
		exists = frappe.db.sql(
			"""
			SELECT 1 FROM information_schema.statistics
			WHERE table_schema = DATABASE() AND table_name = %s AND index_name = %s
			LIMIT 1
			""",
			(table, idx_name),
		)
		if exists:
			continue
		cols_sql = ", ".join(f"`{c}`" for c in cols)
		kind = "UNIQUE INDEX" if unique else "INDEX"
		try:
			frappe.db.sql_ddl(f"CREATE {kind} `{idx_name}` ON `{table}` ({cols_sql})")
		except Exception:
			# Fallback to non-unique index if legacy duplicate rows exist on a site
			if unique:
				frappe.db.sql_ddl(f"CREATE INDEX `{idx_name}` ON `{table}` ({cols_sql})")
