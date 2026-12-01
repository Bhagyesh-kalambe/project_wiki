import requests
import frappe
from frappe.utils import validate_email_address

DEFAULT_USER_API_URL = "https://chambal.mp.gov.in/promotapi/api/ErpNextAPI/get_userdetails"
API_KEY_HEADER = "PROMOT-API-KEY-ERPNEXT"


def _get_api_key():
	api_key = frappe.conf.get("promot_api_key")
	if not api_key:
		frappe.throw("promot_api_key is not configured in site_config.json")
	return api_key


def fetch_external_users():
	"""Fetch all users from the PROMOT User List API."""
	url = frappe.conf.get("promot_user_api_url") or DEFAULT_USER_API_URL
	response = requests.get(
		url,
		headers={API_KEY_HEADER: _get_api_key()},
		timeout=60,
	)
	response.raise_for_status()
	data = response.json()
	if not isinstance(data, list):
		frappe.throw(f"PROMOT User API returned {type(data).__name__}; expected a list.")
	return data


def _resolve_email(row):
	for candidate in (row.get("Email"), row.get("User_Name")):
		if not candidate:
			continue
		cleaned = str(candidate).strip().lower()
		if validate_email_address(cleaned, throw=False):
			return cleaned
	return None


def _split_name(full_name):
	parts = (full_name or "").strip().split()
	if not parts:
		return "User", ""
	if len(parts) == 1:
		return parts[0], ""
	return parts[0], " ".join(parts[1:])


def sync_users(dry_run=True, limit=None):
	"""Synchronize external users into Frappe User records."""
	rows = fetch_external_users()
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

	existing_by_emp_id = {
		r.pw_employee_id: r.name
		for r in frappe.get_all(
			"User",
			filters={"pw_employee_id": (">", 0)},
			fields=["name", "pw_employee_id"],
			limit_page_length=0,
		)
		if r.pw_employee_id
	}
	existing_by_email = {
		r.name.lower(): r.name
		for r in frappe.get_all("User", fields=["name"], limit_page_length=0)
	}

	default_roles = [r for r in ("Knowledge Base Contributor",) if frappe.db.exists("Role", r)]

	prev_in_import = getattr(frappe.flags, "in_import", False)
	if not dry_run:
		frappe.flags.in_import = True

	try:
		for idx, row in enumerate(rows, start=1):
			emp_id = row.get("Employee_Id")
			ext_uid = (row.get("UserId") or "").strip()
			emp_name = (row.get("Employee_Name") or "").strip()
			designation = (row.get("Designation") or "").strip()
			phone = (row.get("Phone") or "").strip()
			is_active = 1 if str(row.get("Active_Status") or "").strip().lower() == "active" else 0
			email = _resolve_email(row)

			if not email:
				result["skipped"] += 1
				continue

			try:
				user_name = existing_by_emp_id.get(emp_id) or existing_by_email.get(email)
				first_name, last_name = _split_name(emp_name or email.split("@")[0])

				if user_name:
					if dry_run:
						result["updated"] += 1
						continue

					user_doc = frappe.get_doc("User", user_name)
					changed = False
					updates = {
						"first_name": first_name,
						"last_name": last_name,
						"phone": phone,
						"enabled": is_active,
						"pw_employee_id": emp_id,
						"pw_external_user_id": ext_uid,
						"pw_designation": designation,
					}
					for field, val in updates.items():
						if user_doc.get(field) != val:
							user_doc.set(field, val)
							changed = True

					existing_roles = {r.role for r in user_doc.roles}
					for role in default_roles:
						if role not in existing_roles:
							user_doc.append("roles", {"role": role})
							changed = True

					if "System Manager" not in existing_roles and user_doc.name != "Administrator":
						if user_doc.user_type != "Website User":
							user_doc.user_type = "Website User"
							changed = True
						filtered_roles = [r for r in user_doc.roles if r.role != "Desk User"]
						if len(filtered_roles) != len(user_doc.roles):
							user_doc.set("roles", filtered_roles)
							changed = True

					if changed:
						user_doc.flags.ignore_password_policy = True
						user_doc.save(ignore_permissions=True)
					if emp_id is not None:
						existing_by_emp_id[emp_id] = user_doc.name
					result["updated"] += 1
				else:
					if dry_run:
						result["created"] += 1
						continue

					user_doc = frappe.get_doc({
						"doctype": "User",
						"email": email,
						"first_name": first_name,
						"last_name": last_name,
						"phone": phone,
						"enabled": is_active,
						"user_type": "Website User",
						"send_welcome_email": 0,
						"pw_employee_id": emp_id,
						"pw_external_user_id": ext_uid,
						"pw_designation": designation,
						"roles": [{"role": r} for r in default_roles],
					})
					user_doc.flags.ignore_password_policy = True
					user_doc.flags.no_welcome_mail = True
					user_doc.insert(ignore_permissions=True)
					existing_by_email[email] = user_doc.name
					if emp_id is not None:
						existing_by_emp_id[emp_id] = user_doc.name
					result["created"] += 1

				if idx % 50 == 0 and not dry_run:
					frappe.db.commit()

			except Exception as e:
				if not dry_run:
					frappe.db.rollback()
				result["failed"] += 1
				result["details"].append({
					"index": idx,
					"employee_id": emp_id,
					"email": email,
					"error": str(e),
				})
	finally:
		frappe.flags.in_import = prev_in_import

	if not dry_run:
		frappe.db.commit()

	return result
