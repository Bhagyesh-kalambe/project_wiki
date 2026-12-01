import frappe

ACCESS_RANK = {
	"Viewer": 1,
	"Read": 1,
	"Review": 2,
	"Contributor": 3,
	"Write": 3,
	"Editor": 4,
	"Manager": 5,
	"Owner": 6,
	"Admin": 7,
}


def is_admin(user=None):
	user = user or frappe.session.user
	if not user or user == "Guest":
		return False
	return user == "Administrator" or "System Manager" in frappe.get_roles(user)


def get_user_project_access(project, user=None):
	"""Return highest wiki_access_level for user in project, or None if not an active member."""
	user = user or frappe.session.user
	if not project or not user or user == "Guest":
		return None
	if is_admin(user):
		return "Admin"

	cache = getattr(frappe.local, "_pw_proj_access_cache", None)
	if cache is None:
		cache = {}
		frappe.local._pw_proj_access_cache = cache

	cache_key = (project, user)
	if cache_key in cache:
		return cache[cache_key]

	from project_wiki.cache import PROJ_ACCESS_TTL_SEC, get_perm_epoch, safe_redis

	epoch = get_perm_epoch()
	redis_key = f"pw_proj_acc:{epoch}:{project}:{user}"
	sentinel = object()

	def _get_cached(c):
		raw = c.get(c.make_key(redis_key))
		if raw is None:
			return sentinel
		txt = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
		return None if txt == "__NONE__" else txt

	cached_res = safe_redis(_get_cached, default=sentinel)
	if cached_res is not sentinel:
		cache[cache_key] = cached_res
		return cached_res

	rows = frappe.get_all(
		"Wiki Project Member",
		filters={"project": project, "user": user, "still_involved": 1},
		pluck="wiki_access_level",
	)
	res = max(rows, key=lambda lvl: ACCESS_RANK.get(lvl, 0)) if rows else None

	def _set_cached(c):
		c.setex(c.make_key(redis_key), PROJ_ACCESS_TTL_SEC, res or "__NONE__")

	safe_redis(_set_cached)
	cache[cache_key] = res
	return res


def clear_permission_cache():
	if hasattr(frappe.local, "_pw_proj_access_cache"):
		frappe.local._pw_proj_access_cache.clear()
	if hasattr(frappe.local, "_pw_doc_meta_cache"):
		frappe.local._pw_doc_meta_cache.clear()


def get_doc_perm_meta(doc_name):
	"""Load lightweight Wiki Document metadata without fetching content/content_json LONGTEXT blobs."""
	if not doc_name:
		frappe.throw("Document name is required.", frappe.DoesNotExistError)
	if not isinstance(doc_name, str):
		return doc_name

	meta_cache = getattr(frappe.local, "_pw_doc_meta_cache", None)
	if meta_cache is None:
		meta_cache = {}
		frappe.local._pw_doc_meta_cache = meta_cache
	if doc_name in meta_cache:
		return meta_cache[doc_name]

	meta = frappe.db.get_value(
		"Wiki Document",
		doc_name,
		["name", "title", "is_personal", "owner_user", "project", "is_published", "restrict_access", "version", "last_edited_by", "modified"],
		as_dict=True,
	)
	if not meta:
		frappe.throw("Document not found.", frappe.DoesNotExistError)
	meta_cache[doc_name] = meta
	return meta


def _is_doc_owner_active_in_project(project, owner_user):
	"""Return True if doc owner is still an active member of project (or an admin)."""
	if not owner_user or not project:
		return False
	if is_admin(owner_user):
		return True
	return bool(get_user_project_access(project, owner_user))


def resolve_document_permission_from_values(
	is_personal,
	owner_user,
	project,
	is_published,
	restrict_access,
	user,
	proj_access,
	share_perm,
	admin=False,
	owner_active=True,
):
	"""Pure permission resolver usable for both single-doc and batch list endpoints."""
	if not user or user == "Guest":
		return None
	if admin:
		return "Admin"

	valid_share = share_perm if share_perm in ("Read", "Write", "Review") else None

	# Personal documents are private to owner + active shares
	if is_personal:
		if owner_user == user:
			return "Owner"
		return valid_share

	# Non-personal project documents always require active project membership
	if not project or not proj_access:
		return None

	if owner_user == user:
		return "Owner"

	# If the creator/previous PM left the project, the active Project Manager inherits Owner permission
	if proj_access == "Manager" and not owner_active:
		return "Owner"

	# Restricted project docs are only visible to owner, active shared project members, or Admin
	if frappe.utils.cint(restrict_access):
		return valid_share

	# Project-wide (restrict_access == 0): default to Read for all project members unless shared otherwise
	if not frappe.utils.cint(is_published) and proj_access != "Manager" and not valid_share:
		return None

	return valid_share or "Read"


def get_document_effective_permission(doc, user=None):
	"""
	Determine effective permission on a Wiki Document:
	Returns one of: 'Admin', 'Owner', 'Manager', 'Editor', 'Contributor', 'Write', 'Review', 'Viewer', 'Read', or None.
	"""
	user = user or frappe.session.user
	if not user or user == "Guest":
		return None
	if is_admin(user):
		return "Admin"

	if isinstance(doc, str):
		doc = get_doc_perm_meta(doc)

	proj_access = None
	if not doc.is_personal and doc.project:
		proj_access = get_user_project_access(doc.project, user)
		if not proj_access:
			return None

	if doc.owner_user == user:
		return "Owner"

	share_perm = frappe.db.get_value(
		"Wiki Document Share",
		{"document": doc.name, "shared_with": user, "is_active": 1},
		"permission_level",
	)
	owner_active = True
	if not doc.is_personal and doc.project and proj_access == "Manager" and doc.owner_user != user:
		owner_active = _is_doc_owner_active_in_project(doc.project, doc.owner_user)

	return resolve_document_permission_from_values(
		is_personal=doc.is_personal,
		owner_user=doc.owner_user,
		project=doc.project,
		is_published=doc.is_published,
		restrict_access=doc.get("restrict_access"),
		user=user,
		proj_access=proj_access,
		share_perm=share_perm,
		admin=False,
		owner_active=owner_active,
	)


def can_read_doc(doc, user=None):
	return get_document_effective_permission(doc, user) is not None


def can_write_doc(doc, user=None):
	perm = get_document_effective_permission(doc, user)
	return perm in ("Admin", "Owner", "Manager", "Editor", "Contributor", "Write")


def can_review_doc(doc, user=None):
	perm = get_document_effective_permission(doc, user)
	return perm in ("Admin", "Owner", "Manager", "Editor", "Contributor", "Write", "Review")


def can_comment_doc(doc, user=None):
	return can_read_doc(doc, user)


def can_manage_shares(doc, user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True
	if isinstance(doc, str):
		doc = get_doc_perm_meta(doc)
	if doc.is_personal:
		return doc.owner_user == user
	if not doc.project:
		return False
	proj_access = get_user_project_access(doc.project, user)
	if not proj_access:
		return False
	if doc.owner_user == user:
		return True
	if proj_access == "Manager":
		if not frappe.utils.cint(doc.get("restrict_access")):
			return True
		if not _is_doc_owner_active_in_project(doc.project, doc.owner_user):
			return True
	return False


def get_wiki_project_conditions(user=None):
	user = user or frappe.session.user
	if not user or user == "Guest":
		return "1=0"
	if is_admin(user):
		return ""
	esc_user = frappe.db.escape(user)
	return (
		f"`tabWiki Project`.name IN ("
		f"SELECT wpm.project FROM `tabWiki Project Member` wpm "
		f"WHERE wpm.user = {esc_user} AND wpm.still_involved = 1"
		f")"
	)


def has_wiki_project_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True
	access = get_user_project_access(doc.name, user)
	if not access:
		return False
	if ptype == "read":
		return True
	if ptype in ("write", "create"):
		return access in ("Manager", "Editor")
	return False


def get_wiki_project_member_conditions(user=None):
	user = user or frappe.session.user
	if not user or user == "Guest":
		return "1=0"
	if is_admin(user):
		return ""
	esc_user = frappe.db.escape(user)
	return (
		f"`tabWiki Project Member`.project IN ("
		f"SELECT wpm_self.project FROM `tabWiki Project Member` wpm_self "
		f"WHERE wpm_self.user = {esc_user} AND wpm_self.still_involved = 1"
		f")"
	)


def has_wiki_project_member_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True
	if ptype != "read":
		return False
	return bool(get_user_project_access(doc.project, user))


def get_wiki_space_conditions(user=None):
	user = user or frappe.session.user
	if not user or user == "Guest":
		return "1=0"
	if is_admin(user):
		return ""
	esc_user = frappe.db.escape(user)
	return (
		f"`tabWiki Space`.project IN ("
		f"SELECT wpm.project FROM `tabWiki Project Member` wpm "
		f"WHERE wpm.user = {esc_user} AND wpm.still_involved = 1"
		f")"
	)


def has_wiki_space_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True
	access = get_user_project_access(doc.project, user)
	if not access:
		return False
	if ptype == "read":
		return True
	if ptype in ("write", "create"):
		return access in ("Manager", "Editor", "Contributor")
	if ptype == "delete":
		return access == "Manager"
	return False


def get_wiki_document_conditions(user=None):
	user = user or frappe.session.user
	if not user or user == "Guest":
		return "1=0"
	if is_admin(user):
		return ""
	esc_user = frappe.db.escape(user)
	active_member_subquery = (
		f"SELECT wpm.project FROM `tabWiki Project Member` wpm "
		f"WHERE wpm.user = {esc_user} AND wpm.still_involved = 1"
	)
	return f"""(
		(`tabWiki Document`.is_personal = 1 AND `tabWiki Document`.owner_user = {esc_user})
		OR (`tabWiki Document`.is_personal = 1 AND `tabWiki Document`.name IN (
			SELECT wds.document FROM `tabWiki Document Share` wds
			WHERE wds.shared_with = {esc_user} AND wds.is_active = 1
		))
		OR (
			`tabWiki Document`.is_personal = 0
			AND `tabWiki Document`.project IN ({active_member_subquery})
			AND (
				`tabWiki Document`.owner_user = {esc_user}
				OR `tabWiki Document`.name IN (
					SELECT wds2.document FROM `tabWiki Document Share` wds2
					WHERE wds2.shared_with = {esc_user} AND wds2.is_active = 1
				)
				OR (
					IFNULL(`tabWiki Document`.restrict_access, 1) = 0
					AND `tabWiki Document`.is_published = 1
				)
				OR (
					`tabWiki Document`.project IN (
						SELECT wpm2.project FROM `tabWiki Project Member` wpm2
						WHERE wpm2.user = {esc_user}
						AND wpm2.still_involved = 1
						AND wpm2.wiki_access_level = 'Manager'
					)
					AND (
						IFNULL(`tabWiki Document`.restrict_access, 1) = 0
						OR (
							IFNULL(`tabWiki Document`.owner_user, '') != 'Administrator'
							AND NOT EXISTS (
								SELECT 1 FROM `tabHas Role` hr_adm
								WHERE hr_adm.parent = `tabWiki Document`.owner_user
								AND hr_adm.parenttype = 'User'
								AND hr_adm.role = 'System Manager'
							)
							AND NOT EXISTS (
								SELECT 1 FROM `tabWiki Project Member` wpm_own
								WHERE wpm_own.project = `tabWiki Document`.project
								AND wpm_own.user = `tabWiki Document`.owner_user
								AND wpm_own.still_involved = 1
							)
						)
					)
				)
			)
		)
	)"""


def has_wiki_document_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True

	if ptype == "create":
		if doc.is_personal:
			return True
		if doc.project:
			access = get_user_project_access(doc.project, user)
			return access in ("Manager", "Editor", "Contributor")
		return False

	if ptype == "read":
		return can_read_doc(doc, user)

	if ptype == "write":
		return can_write_doc(doc, user)

	if ptype == "delete":
		perm = get_document_effective_permission(doc, user)
		return perm in ("Admin", "Owner", "Manager")

	return False


def _child_doc_conditions(table_name, user=None):
	user = user or frappe.session.user
	if not user or user == "Guest":
		return "1=0"
	if is_admin(user):
		return ""
	doc_cond = get_wiki_document_conditions(user)
	return f"`{table_name}`.document IN (SELECT `tabWiki Document`.name FROM `tabWiki Document` WHERE {doc_cond})"


def get_wiki_document_share_conditions(user=None):
	user = user or frappe.session.user
	if not user or user == "Guest":
		return "1=0"
	if is_admin(user):
		return ""
	esc_user = frappe.db.escape(user)
	doc_cond = _child_doc_conditions("tabWiki Document Share", user)
	return f"(`tabWiki Document Share`.shared_with = {esc_user} OR {doc_cond})"


def has_wiki_document_share_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True
	if ptype == "read" and doc.shared_with == user:
		return can_read_doc(doc.document, user)
	return can_manage_shares(doc.document, user)


def get_wiki_document_comment_conditions(user=None):
	return _child_doc_conditions("tabWiki Document Comment", user)


def has_wiki_document_comment_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True
	if ptype in ("read", "create"):
		return can_read_doc(doc.document, user)
	return can_write_doc(doc.document, user)


def get_wiki_document_suggestion_conditions(user=None):
	return _child_doc_conditions("tabWiki Document Suggestion", user)


def has_wiki_document_suggestion_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True
	if ptype == "read":
		return can_read_doc(doc.document, user)
	if ptype == "create":
		return can_review_doc(doc.document, user)
	return can_write_doc(doc.document, user)


def get_wiki_document_version_conditions(user=None):
	return _child_doc_conditions("tabWiki Document Version", user)


def has_wiki_document_version_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True
	if ptype == "read":
		return can_read_doc(doc.document, user)
	return False


def get_wiki_notification_conditions(user=None):
	user = user or frappe.session.user
	if not user or user == "Guest":
		return "1=0"
	if is_admin(user):
		return ""
	return f"`tabWiki Notification`.recipient = {frappe.db.escape(user)}"


def has_wiki_notification_permission(doc, ptype="read", user=None):
	user = user or frappe.session.user
	if is_admin(user):
		return True
	return doc.recipient == user and ptype == "read"


def enforce_admin_only_desk():
	"""Block Desk (/app, /desk, frappe.desk APIs) for everyone except Administrator / System Manager."""
	req = getattr(frappe.local, "request", None)
	if not req:
		return
	path = (req.path or "").strip()
	is_desk_path = (
		path == "/app"
		or path.startswith("/app/")
		or path == "/desk"
		or path.startswith("/desk/")
		or path.startswith("/api/method/frappe.desk.")
	)
	if not is_desk_path:
		return

	user = frappe.session.user
	if user and user != "Guest" and not is_admin(user):
		frappe.throw("Only administrators are allowed to access Desk.", frappe.PermissionError)
