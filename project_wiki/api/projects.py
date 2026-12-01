import frappe
from frappe import _
from project_wiki.permissions import is_admin, get_user_project_access, ACCESS_RANK
from project_wiki.security import enforce_rate_limit


def _require_login():
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Login is required."), frappe.AuthenticationError)
	return user


def _get_pm_names_by_project(project_names):
	"""Return {project: 'PM Name 1, PM Name 2'} for active PMs (falling back to Manager role)."""
	if not project_names:
		return {}

	rows = frappe.get_all(
		"Wiki Project Member",
		filters={
			"project": ("in", list(project_names)),
			"still_involved": 1,
			"wiki_access_level": "Manager",
		},
		fields=["project", "user", "employee_name", "project_role"],
		order_by="employee_name asc",
		limit_page_length=0,
	)
	if not rows:
		return {}

	user_ids = list({r.user for r in rows if r.user})
	full_names = {}
	if user_ids:
		for u in frappe.get_all(
			"User",
			filters={"name": ("in", user_ids)},
			fields=["name", "full_name"],
			limit_page_length=0,
		):
			full_names[u.name] = u.full_name

	pm_only = {}
	mgr_fallback = {}
	for r in rows:
		display = full_names.get(r.user) or r.employee_name or r.user
		if not display:
			continue
		target = pm_only if (r.project_role or "").strip().upper() == "PM" else mgr_fallback
		bucket = target.setdefault(r.project, [])
		if display not in bucket:
			bucket.append(display)

	return {
		proj: ", ".join(pm_only.get(proj) or mgr_fallback.get(proj) or [])
		for proj in project_names
	}


@frappe.whitelist()
def get_my_projects():
	"""Get projects visible to the current user (PMs see their assigned projects; members see theirs)."""
	user = _require_login()

	if is_admin(user):
		projects = frappe.get_all(
			"Wiki Project",
			filters={"is_active": 1},
			fields=["name", "project_name", "project_code", "vertical", "phase", "oic_name", "is_active"],
			order_by="project_name asc",
			limit_page_length=0,
		)
		pm_map = _get_pm_names_by_project([p.name for p in projects])
		for p in projects:
			p.project_role = "System Manager"
			p.access_level = "Manager"
			p.is_pm = True
			p.pm_name = pm_map.get(p.name, "")
		return projects

	memberships = frappe.get_all(
		"Wiki Project Member",
		filters={"user": user, "still_involved": 1},
		fields=["project", "project_role", "wiki_access_level"],
		limit_page_length=0,
	)
	if not memberships:
		return []

	best_by_project = {}
	for m in memberships:
		cur = best_by_project.get(m.project)
		if not cur or ACCESS_RANK.get(m.wiki_access_level, 0) > ACCESS_RANK.get(cur["access_level"], 0):
			best_by_project[m.project] = {
				"project_role": m.project_role,
				"access_level": m.wiki_access_level,
				"is_pm": m.wiki_access_level == "Manager",
			}

	projects = frappe.get_all(
		"Wiki Project",
		filters={"name": ("in", list(best_by_project.keys())), "is_active": 1},
		fields=["name", "project_name", "project_code", "vertical", "phase", "oic_name", "is_active"],
		order_by="project_name asc",
		limit_page_length=0,
	)

	pm_map = _get_pm_names_by_project([p.name for p in projects])
	for p in projects:
		info = best_by_project.get(p.name, {})
		p.project_role = info.get("project_role", "")
		p.access_level = info.get("access_level", "Viewer")
		p.is_pm = info.get("is_pm", False)
		p.pm_name = pm_map.get(p.name, "")

	return projects


@frappe.whitelist()
def get_project_details(project):
	"""Get project metadata, spaces, and user's access level."""
	user = _require_login()
	access = get_user_project_access(project, user)
	if not access:
		frappe.throw(_("You do not have access to this project."), frappe.PermissionError)

	doc = frappe.get_doc("Wiki Project", project)
	spaces = frappe.get_all(
		"Wiki Space",
		filters={"project": project},
		fields=["name", "title", "slug", "icon", "description", "is_default"],
		order_by="is_default desc, title asc",
	)
	if not spaces:
		# Reset read-only snapshot so our locking wait on Wiki Project establishes a post-commit snapshot
		frappe.db.rollback()
		frappe.db.sql("SELECT name FROM `tabWiki Project` WHERE name = %s FOR UPDATE", project)
		spaces = frappe.get_all(
			"Wiki Space",
			filters={"project": project},
			fields=["name", "title", "slug", "icon", "description", "is_default"],
			order_by="is_default desc, title asc",
		)
		if not spaces:
			default_space = frappe.get_doc({
				"doctype": "Wiki Space",
				"title": "General Documentation",
				"project": project,
				"slug": "general",
				"icon": "",
				"is_default": 1,
				"description": f"Default documentation space for {doc.project_name}",
				"created_by_user": user,
			}).insert(ignore_permissions=True)
			frappe.db.commit()
			spaces = [{
				"name": default_space.name,
				"title": default_space.title,
				"slug": default_space.slug,
				"icon": default_space.icon,
				"description": default_space.description,
				"is_default": default_space.is_default,
			}]

	member_count = frappe.db.sql(
		"SELECT COUNT(DISTINCT user) FROM `tabWiki Project Member` WHERE project = %s AND still_involved = 1",
		project,
	)[0][0]
	doc_count = frappe.db.count("Wiki Document", {"project": project, "is_personal": 0})

	pm_map = _get_pm_names_by_project([doc.name])
	return {
		"name": doc.name,
		"project_name": doc.project_name,
		"project_code": doc.project_code,
		"vertical": doc.vertical,
		"phase": doc.phase,
		"oic_name": doc.oic_name,
		"pm_name": pm_map.get(doc.name, ""),
		"is_active": doc.is_active,
		"description": doc.description,
		"access_level": "Manager" if access == "Admin" else access,
		"is_pm": access in ("Admin", "Manager"),
		"can_write": access in ("Admin", "Manager", "Editor", "Contributor"),
		"member_count": int(member_count or 0),
		"document_count": doc_count,
		"spaces": spaces,
	}


@frappe.whitelist()
def create_space(project, title, icon="", description=""):
	"""Create a new documentation space within a project."""
	user = _require_login()
	enforce_rate_limit("create_space", limit=20, window_sec=60, key_type="user")
	access = get_user_project_access(project, user)
	if access not in ("Admin", "Manager", "Editor", "Contributor"):
		frappe.throw(_("You do not have permission to create spaces in this project."), frappe.PermissionError)

	clean_title = (title or "").strip()
	if not clean_title:
		frappe.throw(_("Space title cannot be empty."))

	space = frappe.get_doc({
		"doctype": "Wiki Space",
		"title": clean_title,
		"project": project,
		"icon": icon or "",
		"description": description or "",
		"is_default": 0,
		"created_by_user": user,
	})
	space.insert(ignore_permissions=True)
	frappe.db.commit()
	return {
		"name": space.name,
		"title": space.title,
		"slug": space.slug,
		"icon": space.icon,
		"description": space.description,
		"is_default": space.is_default,
	}


@frappe.whitelist()
def get_project_members(project):
	"""Return all team members belonging to a project (visible to PMs and project members)."""
	user = _require_login()
	access = get_user_project_access(project, user)
	if not access:
		frappe.throw(_("You do not have access to this project."), frappe.PermissionError)

	rows = frappe.get_all(
		"Wiki Project Member",
		filters={"project": project, "still_involved": 1},
		fields=[
			"name",
			"user",
			"employee_id",
			"employee_name",
			"project_role",
			"wiki_access_level",
			"actual_designation",
			"start_date",
		],
		order_by="employee_name asc",
		limit_page_length=0,
	)

	user_ids = list({r.user for r in rows if r.user})
	user_map = {}
	if user_ids:
		for u in frappe.get_all(
			"User",
			filters={"name": ("in", user_ids)},
			fields=["name", "full_name", "email", "user_image", "pw_designation"],
			limit_page_length=0,
		):
			user_map[u.name] = u

	merged = {}
	for r in rows:
		uinfo = user_map.get(r.user, {})
		cur = merged.get(r.user)
		if not cur:
			merged[r.user] = {
				"user": r.user,
				"employee_id": r.employee_id,
				"full_name": uinfo.get("full_name") or r.employee_name or r.user,
				"email": uinfo.get("email") or r.user,
				"user_image": uinfo.get("user_image"),
				"roles": [r.project_role] if r.project_role else [],
				"wiki_access_level": r.wiki_access_level,
				"actual_designation": r.actual_designation or uinfo.get("pw_designation") or "",
				"start_date": str(r.start_date) if r.start_date else "",
			}
		else:
			if r.project_role and r.project_role not in cur["roles"]:
				cur["roles"].append(r.project_role)
			if ACCESS_RANK.get(r.wiki_access_level, 0) > ACCESS_RANK.get(cur["wiki_access_level"], 0):
				cur["wiki_access_level"] = r.wiki_access_level

	members = sorted(
		merged.values(),
		key=lambda m: (-ACCESS_RANK.get(m["wiki_access_level"], 0), m["full_name"].lower()),
	)
	for m in members:
		m["project_role"] = ", ".join(m["roles"])
	return members
