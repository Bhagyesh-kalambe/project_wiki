import frappe

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/project-wiki"
		raise frappe.Redirect
	context.no_cache = 1
	context.full_width = True
	context.is_sys_mgr = "System Manager" in frappe.get_roles(frappe.session.user)
	context.user_fullname = frappe.db.get_value("User", frappe.session.user, "full_name") or frappe.session.user
