import frappe

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/project-wiki/personal"
		raise frappe.Redirect
	context.no_cache = 1
	context.full_width = True
