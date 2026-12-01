import requests
import frappe
from frappe.utils import now_datetime

DEFAULT_PROJECT_API_URL = "https://chambal.mp.gov.in/promotapi/api/ErpNextAPI/get_Projectetails"
API_KEY_HEADER = "PROMOT-API-KEY-ERPNEXT"


def _get_api_key():
	api_key = frappe.conf.get("promot_api_key")
	if not api_key:
		frappe.throw("promot_api_key is not configured in site_config.json")
	return api_key


def fetch_external_projects():
	"""Fetch all projects from the PROMOT Project List API."""
	url = frappe.conf.get("promot_project_api_url") or DEFAULT_PROJECT_API_URL
	response = requests.get(
		url,
		headers={API_KEY_HEADER: _get_api_key()},
		timeout=60,
	)
	response.raise_for_status()
	data = response.json()
	if not isinstance(data, list):
		frappe.throw(f"PROMOT Project API returned {type(data).__name__}; expected a list.")
	return data


def sync_projects(dry_run=True, limit=None):
	"""Synchronize external projects into Wiki Project DocType."""
	rows = fetch_external_projects()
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

	existing_by_ext_id = {
		r.external_project_id: r.name
		for r in frappe.get_all(
			"Wiki Project",
			filters={"external_project_id": ("is", "set")},
			fields=["name", "external_project_id"],
			limit_page_length=0,
		)
		if r.external_project_id is not None
	}
	existing_by_code = {
		r.project_code: r.name
		for r in frappe.get_all("Wiki Project", fields=["name", "project_code"], limit_page_length=0)
		if r.project_code
	}

	for idx, row in enumerate(rows, start=1):
		ext_id = row.get("Project_Id")
		project_code = (row.get("Project_Code") or "").strip() or f"PROJ-{ext_id}"
		project_name = (row.get("Project_Name") or "").strip() or project_code
		vertical = (row.get("Vertical") or "").strip()
		phase = (row.get("PhaseName") or "").strip()
		oic_id = row.get("OIC_Id")
		oic_name = (row.get("OIC_Name") or "").strip()
		is_active = 1 if str(row.get("isActive") or "").strip().lower() == "active" else 0

		if not ext_id:
			result["skipped"] += 1
			continue

		try:
			existing_name = existing_by_ext_id.get(ext_id) or existing_by_code.get(project_code)

			if existing_name:
				if dry_run:
					result["updated"] += 1
					continue

				doc = frappe.get_doc("Wiki Project", existing_name)
				updates = {
					"project_name": project_name,
					"external_project_id": ext_id,
					"vertical": vertical,
					"phase": phase,
					"oic_id": oic_id,
					"oic_name": oic_name,
					"is_active": is_active,
				}
				changed = False
				for field, val in updates.items():
					if doc.get(field) != val:
						doc.set(field, val)
						changed = True

				if changed:
					doc.last_synced_on = now_datetime()
					doc.save(ignore_permissions=True)
				existing_by_ext_id[ext_id] = doc.name
				result["updated"] += 1
			else:
				if dry_run:
					result["created"] += 1
					continue

				doc = frappe.get_doc({
					"doctype": "Wiki Project",
					"project_code": project_code,
					"project_name": project_name,
					"external_project_id": ext_id,
					"vertical": vertical,
					"phase": phase,
					"oic_id": oic_id,
					"oic_name": oic_name,
					"is_active": is_active,
					"last_synced_on": now_datetime(),
				})
				doc.insert(ignore_permissions=True)
				existing_by_ext_id[ext_id] = doc.name
				existing_by_code[project_code] = doc.name
				result["created"] += 1

			if idx % 50 == 0 and not dry_run:
				frappe.db.commit()

		except Exception as e:
			if not dry_run:
				frappe.db.rollback()
			result["failed"] += 1
			result["details"].append({
				"index": idx,
				"external_project_id": ext_id,
				"project_code": project_code,
				"error": str(e),
			})

	if not dry_run:
		frappe.db.commit()

	return result
