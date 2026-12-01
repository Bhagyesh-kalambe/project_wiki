from datetime import datetime
import requests
import frappe

DEFAULT_MAPPING_API_URL = "https://chambal.mp.gov.in/promotapi/api/ErpNextAPI/Get_Project_UserMapping"
API_KEY_HEADER = "PROMOT-API-KEY-ERPNEXT"

MANAGER_ROLES = {"pm", "project manager", "project executive"}
EDITOR_ROLES = {"tech lead", "solution architecture", "ba", "business analyst"}
CONTRIBUTOR_ROLES = {"developer", "tester", "dba"}


def _get_api_key():
	api_key = frappe.conf.get("promot_api_key")
	if not api_key:
		frappe.throw("promot_api_key is not configured in site_config.json")
	return api_key


def fetch_external_mappings():
	"""Fetch all project-user mappings from the PROMOT Mapping API."""
	url = frappe.conf.get("promot_mapping_api_url") or DEFAULT_MAPPING_API_URL
	response = requests.get(
		url,
		headers={API_KEY_HEADER: _get_api_key()},
		timeout=60,
	)
	response.raise_for_status()
	data = response.json()
	if not isinstance(data, list):
		frappe.throw(f"PROMOT Mapping API returned {type(data).__name__}; expected a list.")
	return data


def derive_access_level(project_designation):
	"""Map Project_Designation_Name to Wiki access level."""
	norm = " ".join(str(project_designation or "").strip().lower().split())
	if norm in MANAGER_ROLES:
		return "Manager"
	if norm in EDITOR_ROLES:
		return "Editor"
	if norm in CONTRIBUTOR_ROLES:
		return "Contributor"
	return "Viewer"


def _parse_date(date_str):
	val = (date_str or "").strip()
	if not val:
		return None
	for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
		try:
			return datetime.strptime(val, fmt).strftime("%Y-%m-%d")
		except ValueError:
			continue
	return None


def sync_mappings(dry_run=True, limit=None):
	"""Synchronize external project-user mappings into Wiki Project Member."""
	rows = fetch_external_mappings()
	if limit:
		rows = rows[: int(limit)]

	result = {
		"total": len(rows),
		"created": 0,
		"updated": 0,
		"skipped": 0,
		"failed": 0,
		"details": [],
	}

	user_by_emp_id = {
		r.pw_employee_id: r.name
		for r in frappe.get_all(
			"User",
			filters={"pw_employee_id": (">", 0)},
			fields=["name", "pw_employee_id"],
			limit_page_length=0,
		)
		if r.pw_employee_id
	}
	project_by_ext_id = {
		r.external_project_id: r.name
		for r in frappe.get_all(
			"Wiki Project",
			filters={"external_project_id": ("is", "set")},
			fields=["name", "external_project_id"],
			limit_page_length=0,
		)
		if r.external_project_id is not None
	}
	existing_members = {
		r.mapping_key: r.name
		for r in frappe.get_all(
			"Wiki Project Member",
			filters={"mapping_key": ("is", "set")},
			fields=["name", "mapping_key"],
			limit_page_length=0,
		)
		if r.mapping_key
	}

	kb_editor_exists = frappe.db.exists("Role", "Knowledge Base Editor")
	users_needing_editor = set()

	for idx, row in enumerate(rows, start=1):
		ext_proj_id = row.get("Project_Id")
		emp_id = row.get("Employee_Id")
		role_id = row.get("Role_Id") or 0

		project_name = project_by_ext_id.get(ext_proj_id)
		user_name = user_by_emp_id.get(emp_id)

		if not project_name or not user_name:
			result["skipped"] += 1
			continue

		project_role = (row.get("Project_Designation_Name") or "").strip()
		actual_designation = (row.get("Actual_Designation_Name") or "").strip()
		employee_name = (row.get("Employee_Name") or "").strip()
		still_involved = 1 if str(row.get("Still_Involved") or "").strip().lower() == "yes" else 0
		access_level = derive_access_level(project_role)
		start_date = _parse_date(row.get("Start_Date"))
		end_date = _parse_date(row.get("End_Date"))
		proj_status = (row.get("Project_Current_Status") or "").strip()
		mapping_key = f"{ext_proj_id}:{emp_id}:{role_id}"

		if still_involved and access_level in ("Manager", "Editor"):
			users_needing_editor.add(user_name)

		try:
			existing_name = existing_members.get(mapping_key)
			if existing_name:
				if dry_run:
					result["updated"] += 1
					continue

				doc = frappe.get_doc("Wiki Project Member", existing_name)
				changed = False
				updates = {
					"project": project_name,
					"user": user_name,
					"employee_id": emp_id,
					"employee_name": employee_name,
					"project_role": project_role,
					"wiki_access_level": access_level,
					"role_id": role_id,
					"still_involved": still_involved,
					"start_date": start_date,
					"end_date": end_date,
					"actual_designation": actual_designation,
					"project_current_status": proj_status,
				}
				for field, val in updates.items():
					if doc.get(field) != val:
						doc.set(field, val)
						changed = True
				if changed:
					doc.save(ignore_permissions=True)
				result["updated"] += 1
			else:
				if dry_run:
					result["created"] += 1
					continue

				doc = frappe.get_doc({
					"doctype": "Wiki Project Member",
					"project": project_name,
					"user": user_name,
					"employee_id": emp_id,
					"employee_name": employee_name,
					"project_role": project_role,
					"wiki_access_level": access_level,
					"role_id": role_id,
					"mapping_key": mapping_key,
					"still_involved": still_involved,
					"start_date": start_date,
					"end_date": end_date,
					"actual_designation": actual_designation,
					"project_current_status": proj_status,
				})
				doc.insert(ignore_permissions=True)
				existing_members[mapping_key] = doc.name
				result["created"] += 1

			if idx % 100 == 0 and not dry_run:
				frappe.db.commit()

		except Exception as e:
			if not dry_run:
				frappe.db.rollback()
			result["failed"] += 1
			result["details"].append({
				"index": idx,
				"mapping_key": mapping_key,
				"error": str(e),
			})

	# Grant built-in Knowledge Base Editor role to Managers & Editors
	if not dry_run and kb_editor_exists and users_needing_editor:
		for uname in users_needing_editor:
			if not frappe.db.exists("Has Role", {"parent": uname, "role": "Knowledge Base Editor"}):
				user_doc = frappe.get_doc("User", uname)
				user_doc.append("roles", {"role": "Knowledge Base Editor"})
				user_doc.flags.ignore_password_policy = True
				user_doc.save(ignore_permissions=True)
		frappe.db.commit()

	if not dry_run:
		result["reassigned_docs"] = reconcile_orphaned_project_doc_owners()
		from project_wiki.cache import bump_perm_epoch

		bump_perm_epoch()

	return result


def reconcile_orphaned_project_doc_owners(projects=None):
	"""Transfer Wiki Document ownership to the current project PM if the document owner left the project."""
	doc_filters = {"is_personal": 0}
	if projects:
		doc_filters["project"] = ("in", list(projects))

	docs = frappe.get_all(
		"Wiki Document",
		filters=doc_filters,
		fields=["name", "project", "owner_user"],
		limit_page_length=0,
	)
	if not docs:
		return 0

	target_projects = list({d.project for d in docs if d.project})
	if not target_projects:
		return 0

	enabled_users = set(
		frappe.get_all("User", filters={"enabled": 1}, pluck="name")
	)
	active_pairs = set()
	pm_candidates = {}
	mgr_fallback = {}

	members = frappe.get_all(
		"Wiki Project Member",
		filters={"project": ("in", target_projects), "still_involved": 1},
		fields=["project", "user", "wiki_access_level", "project_role"],
		order_by="modified asc",
		limit_page_length=0,
	)
	for m in members:
		if not m.user or m.user not in enabled_users:
			continue
		active_pairs.add((m.project, m.user))
		if m.wiki_access_level == "Manager":
			is_pm_role = (m.project_role or "").strip().upper() in {"PM", "PROJECT MANAGER"}
			if is_pm_role and m.project not in pm_candidates:
				pm_candidates[m.project] = m.user
			elif m.project not in mgr_fallback:
				mgr_fallback[m.project] = m.user

	reassigned = 0
	for d in docs:
		if not d.project:
			continue
		new_pm = pm_candidates.get(d.project) or mgr_fallback.get(d.project)
		if not new_pm or d.owner_user == new_pm:
			continue
		# Keep Administrator-owned system docs and still-active project members untouched
		if d.owner_user == "Administrator" or (d.project, d.owner_user) in active_pairs:
			continue

		frappe.db.set_value("Wiki Document", d.name, "owner_user", new_pm, update_modified=False)
		frappe.db.sql(
			"UPDATE `tabWiki Document Share` SET is_active = 0 WHERE document = %s AND shared_with = %s AND is_active = 1",
			(d.name, new_pm),
		)
		reassigned += 1

	if reassigned:
		frappe.db.commit()
		from project_wiki.cache import bump_perm_epoch

		bump_perm_epoch()
	return reassigned
