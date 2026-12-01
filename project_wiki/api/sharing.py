import frappe
from frappe import _
from project_wiki.api.documents import _get_user_full_names
from project_wiki.cache import bump_perm_epoch, invalidate_notification_cache
from project_wiki.permissions import can_manage_shares, get_doc_perm_meta, is_admin
from project_wiki.security import enforce_rate_limit


def _require_login():
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Login is required."), frappe.AuthenticationError)
	return user


@frappe.whitelist()
def share_document(document, shared_with, permission_level="Read"):
	"""Share a document with a user using Read, Write, or Review permission."""
	user = _require_login()
	enforce_rate_limit("share_document", limit=60, window_sec=60, key_type="user")
	frappe.db.sql("SELECT name FROM `tabWiki Document` WHERE name = %s FOR UPDATE", document)
	doc = get_doc_perm_meta(document)

	if not can_manage_shares(doc, user):
		frappe.throw(_("Only the document owner or project manager can share this document."), frappe.PermissionError)

	if permission_level not in ("Read", "Write", "Review"):
		frappe.throw(_("Permission level must be Read, Write, or Review."))

	if shared_with == doc.owner_user:
		frappe.throw(_("Document owner already has full access."))

	if not frappe.db.exists("User", {"name": shared_with, "enabled": 1}):
		frappe.throw(_("Target user does not exist or is disabled."))

	# For project documents, verify target user is a member of the same project
	if not doc.is_personal and doc.project:
		is_member = frappe.db.exists(
			"Wiki Project Member",
			{"project": doc.project, "user": shared_with, "still_involved": 1},
		)
		if not is_member and not is_admin(user):
			frappe.throw(_("Project documents can only be shared with members of the same project."))

	existing = frappe.db.get_value(
		"Wiki Document Share",
		{"document": document, "shared_with": shared_with},
		"name",
	)
	if existing:
		frappe.db.set_value(
			"Wiki Document Share",
			existing,
			{
				"permission_level": permission_level,
				"is_active": 1,
				"shared_by": user,
			},
		)
	else:
		try:
			frappe.get_doc({
				"doctype": "Wiki Document Share",
				"document": document,
				"shared_with": shared_with,
				"shared_by": user,
				"permission_level": permission_level,
				"is_active": 1,
			}).insert(ignore_permissions=True)
		except frappe.DuplicateEntryError:
			existing = frappe.db.get_value(
				"Wiki Document Share",
				{"document": document, "shared_with": shared_with},
				"name",
			)
			if existing:
				frappe.db.set_value(
					"Wiki Document Share",
					existing,
					{"permission_level": permission_level, "is_active": 1, "shared_by": user},
				)

	frappe.db.commit()
	invalidate_notification_cache([shared_with])
	return {"success": True, "shared_with": shared_with, "permission_level": permission_level}


@frappe.whitelist()
def update_share_permission(document, shared_with, permission_level):
	"""Update an existing share's permission level."""
	return share_document(document=document, shared_with=shared_with, permission_level=permission_level)


@frappe.whitelist()
def revoke_share(document, shared_with):
	"""Revoke a user's access share on a document."""
	user = _require_login()
	doc = get_doc_perm_meta(document)

	if not can_manage_shares(doc, user):
		frappe.throw(_("Only the document owner or project manager can revoke sharing."), frappe.PermissionError)

	existing = frappe.db.get_value(
		"Wiki Document Share",
		{"document": document, "shared_with": shared_with, "is_active": 1},
		"name",
	)
	if existing:
		frappe.db.set_value("Wiki Document Share", existing, "is_active", 0)
		frappe.db.commit()
		invalidate_notification_cache([shared_with])

	return {"success": True}


@frappe.whitelist()
def get_document_shares(document):
	"""List active shares for a document."""
	user = _require_login()
	doc = get_doc_perm_meta(document)

	if not can_manage_shares(doc, user):
		frappe.throw(_("You do not have permission to view shares for this document."), frappe.PermissionError)

	shares = frappe.get_all(
		"Wiki Document Share",
		filters={"document": document, "is_active": 1},
		fields=["name", "shared_with", "shared_by", "permission_level", "modified"],
		order_by="modified desc",
		limit_page_length=0,
	)
	user_names = _get_user_full_names(
		[s.get("shared_with") for s in shares] + [s.get("shared_by") for s in shares]
	)
	for s in shares:
		s["shared_with_name"] = user_names.get(s["shared_with"], s["shared_with"])
		s["shared_by_name"] = user_names.get(s["shared_by"], s["shared_by"])
		s["modified"] = str(s["modified"])
	return shares


@frappe.whitelist()
def get_shareable_users(document, query=""):
	"""List team members (for project docs) or colleagues (for personal docs) eligible for sharing."""
	user = _require_login()
	enforce_rate_limit("user_lookup", limit=60, window_sec=60, key_type="user")
	doc = get_doc_perm_meta(document)
	if not can_manage_shares(doc, user):
		frappe.throw(_("Only the document owner or project manager can share this document."), frappe.PermissionError)

	q = (query or "").strip().lower()

	if not doc.is_personal and doc.project:
		members = frappe.get_all(
			"Wiki Project Member",
			filters={"project": doc.project, "still_involved": 1, "user": ("!=", doc.owner_user)},
			fields=["user", "employee_name", "project_role"],
			limit_page_length=0,
		)
		full_names = _get_user_full_names([m.user for m in members])
		seen = {}
		for m in members:
			if not m.user or m.user == user:
				continue
			full_name = full_names.get(m.user) or m.employee_name or m.user
			if q and q not in full_name.lower() and q not in m.user.lower():
				continue
			if m.user not in seen:
				seen[m.user] = {
					"user": m.user,
					"full_name": full_name,
					"role": m.project_role or "Member",
				}
		return sorted(seen.values(), key=lambda x: x["full_name"].lower())

	# Personal document: find fellow project teammates first, or active users
	my_projects = frappe.get_all(
		"Wiki Project Member",
		filters={"user": user, "still_involved": 1},
		pluck="project",
	)
	if my_projects:
		teammates = frappe.get_all(
			"Wiki Project Member",
			filters={"project": ("in", my_projects), "still_involved": 1, "user": ("!=", user)},
			pluck="user",
			distinct=True,
		)
		if teammates:
			users = frappe.get_all(
				"User",
				filters={"name": ("in", teammates), "enabled": 1},
				fields=["name as user", "full_name", "pw_designation as role"],
				limit_page_length=100,
			)
			if q:
				users = [u for u in users if q in (u.full_name or "").lower() or q in u.user.lower()]
			return sorted(users, key=lambda x: (x.full_name or x.user).lower())

	# Without shared project teammates, require an explicit 3+ character query instead of dumping all users
	if len(q) < 3:
		return []

	users = frappe.get_all(
		"User",
		filters={"enabled": 1, "name": ("not in", [user, "Administrator", "Guest"]), "user_type": "Website User"},
		or_filters={"full_name": ("like", f"%{q}%"), "name": ("like", f"%{q}%")},
		fields=["name as user", "full_name", "pw_designation as role"],
		limit_page_length=15,
	)
	return users


@frappe.whitelist()
def set_document_visibility(document, restrict_access):
	"""Toggle whether a project document is restricted to selected members only (1) or visible to all project members (0)."""
	user = _require_login()
	doc = get_doc_perm_meta(document)
	if not can_manage_shares(doc, user):
		frappe.throw(_("Only the document owner or project manager can change document visibility."), frappe.PermissionError)

	val = 1 if doc.is_personal else (1 if int(restrict_access) else 0)
	if frappe.utils.cint(doc.get("restrict_access")) != val:
		frappe.db.set_value("Wiki Document", doc.name, "restrict_access", val, update_modified=False)
		frappe.db.commit()
		bump_perm_epoch()
	return {"success": True, "restrict_access": val}


@frappe.whitelist()
def get_member_permissions_matrix(document):
	"""Return visibility settings plus all eligible members and their current permission ('None', 'Read', 'Write', 'Review')."""
	user = _require_login()
	doc = get_doc_perm_meta(document)
	if not can_manage_shares(doc, user):
		frappe.throw(_("You do not have permission to manage document permissions."), frappe.PermissionError)

	users = get_shareable_users(document=document)
	shares = frappe.get_all(
		"Wiki Document Share",
		filters={"document": document, "is_active": 1},
		fields=["shared_with", "permission_level"],
		limit_page_length=0,
	)
	share_map = {s.shared_with: s.permission_level for s in shares}

	restrict_val = 1 if doc.is_personal else frappe.utils.cint(doc.get("restrict_access"))
	default_level = "None" if restrict_val else "Read"

	members = []
	for u in users:
		uid = u["user"]
		members.append({
			"user": uid,
			"full_name": u.get("full_name") or uid,
			"role": u.get("role") or "",
			"permission_level": share_map.get(uid, default_level),
		})

	return {
		"document": doc.name,
		"is_personal": doc.is_personal,
		"restrict_access": restrict_val,
		"owner_user": doc.owner_user,
		"owner_name": _get_user_full_names([doc.owner_user]).get(doc.owner_user, doc.owner_user),
		"members": members,
	}
