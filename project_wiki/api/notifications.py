import html as html_lib
import re
import frappe
from frappe import _

from project_wiki.cache import (
	get_cached_notifications,
	get_user_full_names_cached,
	invalidate_notification_cache,
	set_cached_notifications,
)
from project_wiki.permissions import (
	ACCESS_RANK,
	can_read_doc,
	get_doc_perm_meta,
	is_admin,
	resolve_document_permission_from_values,
)
from project_wiki.security import enforce_rate_limit

MENTION_SPAN_RE = re.compile(
	r'<span[^>]*\bdata-mention\s*=\s*["\']true["\'][^>]*\bdata-user\s*=\s*["\']([^"\']+)["\'][^>]*>|'
	r'<span[^>]*\bdata-user\s*=\s*["\']([^"\']+)["\'][^>]*\bdata-mention\s*=\s*["\']true["\'][^>]*>',
	re.IGNORECASE,
)


def _require_login():
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Login is required."), frappe.AuthenticationError)
	return user


def extract_mentioned_users(html_content):
	"""Return a set of user IDs tagged via @mention spans in HTML content."""
	if not html_content:
		return set()
	users = set()
	for g1, g2 in MENTION_SPAN_RE.findall(html_content):
		raw = html_lib.unescape((g1 or g2 or "").strip())
		if raw:
			users.add(raw)
	return users


def create_wiki_notifications(recipients, sender, document, notification_type, title, message="", project=None, reference_name=""):
	"""Create Wiki Notification rows for valid enabled recipients (excluding sender)."""
	if not recipients:
		return []
	clean_recipients = [r for r in dict.fromkeys(recipients) if r and r != sender]
	if not clean_recipients:
		return []

	valid_users = set(
		frappe.get_all(
			"User",
			filters={"name": ("in", clean_recipients), "enabled": 1},
			pluck="name",
		)
	)
	created = []
	for rec in clean_recipients:
		if rec not in valid_users:
			continue
		doc = frappe.get_doc({
			"doctype": "Wiki Notification",
			"recipient": rec,
			"sender": sender,
			"document": document,
			"project": project,
			"notification_type": notification_type,
			"title": (title or "")[:140],
			"message": (message or "")[:500],
			"reference_name": reference_name or "",
			"is_read": 0,
		})
		doc.insert(ignore_permissions=True)
		created.append(doc.name)
	if created:
		invalidate_notification_cache(clean_recipients)
	return created


@frappe.whitelist()
def get_mentionable_users(document, query=""):
	"""Return project members (for project docs) or colleagues (for personal docs) eligible for @mention."""
	user = _require_login()
	enforce_rate_limit("user_lookup", limit=60, window_sec=60, key_type="user")
	doc = get_doc_perm_meta(document)
	if not can_read_doc(doc, user):
		frappe.throw(_("You do not have permission to view this document."), frappe.PermissionError)

	q = (query or "").strip().lower()

	if not doc.is_personal and doc.project:
		members = frappe.get_all(
			"Wiki Project Member",
			filters={"project": doc.project, "still_involved": 1},
			fields=["user", "employee_name", "project_role"],
			limit_page_length=0,
		)
		user_ids = list({m.user for m in members if m.user})
		full_names = {}
		if user_ids:
			for u in frappe.get_all(
				"User",
				filters={"name": ("in", user_ids), "enabled": 1},
				fields=["name", "full_name"],
				limit_page_length=0,
			):
				full_names[u.name] = u.full_name or u.name
		seen = {}
		for m in members:
			if not m.user or m.user not in full_names:
				continue
			fname = full_names.get(m.user) or m.employee_name or m.user
			if q and q not in fname.lower() and q not in m.user.lower():
				continue
			if m.user not in seen:
				seen[m.user] = {
					"user": m.user,
					"full_name": fname,
					"role": m.project_role or "Member",
				}
		return sorted(seen.values(), key=lambda x: x["full_name"].lower())

	# Personal document: shared users + project teammates
	candidate_ids = set(
		frappe.get_all(
			"Wiki Document Share",
			filters={"document": doc.name, "is_active": 1},
			pluck="shared_with",
		)
	)
	my_projects = frappe.get_all(
		"Wiki Project Member",
		filters={"user": user, "still_involved": 1},
		pluck="project",
	)
	if my_projects:
		candidate_ids.update(
			frappe.get_all(
				"Wiki Project Member",
				filters={"project": ("in", my_projects), "still_involved": 1},
				pluck="user",
			)
		)
	candidate_ids.discard(user)
	if not candidate_ids:
		return []
	users = frappe.get_all(
		"User",
		filters={"name": ("in", list(candidate_ids)), "enabled": 1},
		fields=["name as user", "full_name", "pw_designation as role"],
		limit_page_length=0,
	)
	res = []
	for u in users:
		fname = u.full_name or u.user
		if q and q not in fname.lower() and q not in u.user.lower():
			continue
		res.append({"user": u.user, "full_name": fname, "role": u.role or "Teammate"})
	return sorted(res, key=lambda x: x["full_name"].lower())


def _filter_readable_docs(doc_ids, user):
	"""Return {doc_name: doc_meta} for documents user can currently read (batch queries, zero N+1)."""
	clean_ids = [d for d in set(doc_ids or ()) if d]
	if not clean_ids:
		return {}

	docs = frappe.get_all(
		"Wiki Document",
		filters={"name": ("in", clean_ids)},
		fields=["name", "title", "project", "is_personal", "is_published", "restrict_access", "owner_user"],
		limit_page_length=0,
	)
	if not docs:
		return {}

	admin = is_admin(user)
	if admin:
		return {d.name: d for d in docs}

	proj_ids = list({d.project for d in docs if not d.is_personal and d.project})
	proj_access_map = {}
	if proj_ids:
		for m in frappe.get_all(
			"Wiki Project Member",
			filters={"project": ("in", proj_ids), "user": user, "still_involved": 1},
			fields=["project", "wiki_access_level"],
			limit_page_length=0,
		):
			cur = proj_access_map.get(m.project)
			if not cur or ACCESS_RANK.get(m.wiki_access_level, 0) > ACCESS_RANK.get(cur, 0):
				proj_access_map[m.project] = m.wiki_access_level

	share_map = {}
	for s in frappe.get_all(
		"Wiki Document Share",
		filters={"document": ("in", [d.name for d in docs]), "shared_with": user, "is_active": 1},
		fields=["document", "permission_level"],
		limit_page_length=0,
	):
		share_map[s.document] = s.permission_level

	mgr_projects = [p for p, lvl in proj_access_map.items() if lvl == "Manager"]
	active_owners_by_proj = {}
	if mgr_projects:
		owner_ids = list({d.owner_user for d in docs if not d.is_personal and d.project in mgr_projects and d.owner_user and d.owner_user != user})
		if owner_ids:
			for m in frappe.get_all(
				"Wiki Project Member",
				filters={"project": ("in", mgr_projects), "user": ("in", owner_ids), "still_involved": 1},
				fields=["project", "user"],
				limit_page_length=0,
			):
				active_owners_by_proj.setdefault(m.project, set()).add(m.user)

	readable = {}
	for d in docs:
		proj_acc = proj_access_map.get(d.project) if d.project else None
		owner_active = True
		if not d.is_personal and d.project and proj_acc == "Manager" and d.owner_user and d.owner_user != user and d.owner_user != "Administrator":
			owner_active = d.owner_user in active_owners_by_proj.get(d.project, set())
		perm = resolve_document_permission_from_values(
			is_personal=d.is_personal,
			owner_user=d.owner_user,
			project=d.project,
			is_published=d.is_published,
			restrict_access=d.restrict_access,
			user=user,
			proj_access=proj_acc,
			share_perm=share_map.get(d.name),
			admin=False,
			owner_active=owner_active,
		)
		if perm:
			readable[d.name] = d
	return readable


@frappe.whitelist()
def get_my_notifications(limit=25, unread_only=0):
	"""Return current user's notifications and unread count (filtered to still-readable documents)."""
	user = _require_login()
	limit_val = max(1, min(int(limit or 25), 100))
	unread_flag = int(unread_only or 0)

	cached = get_cached_notifications(user, limit_val, unread_flag)
	if cached is not None:
		return cached

	filters = {"recipient": user}
	if unread_flag:
		filters["is_read"] = 0

	rows = frappe.get_all(
		"Wiki Notification",
		filters=filters,
		fields=[
			"name",
			"sender",
			"document",
			"project",
			"notification_type",
			"title",
			"message",
			"is_read",
			"reference_name",
			"modified",
		],
		order_by="modified desc",
		limit_page_length=max(limit_val * 2, 50),
	)
	unread_rows = frappe.get_all(
		"Wiki Notification",
		filters={"recipient": user, "is_read": 0},
		fields=["document"],
		limit_page_length=0,
	)

	all_doc_ids = {r.document for r in rows if r.document} | {r.document for r in unread_rows if r.document}
	readable_docs = _filter_readable_docs(all_doc_ids, user)

	visible_rows = [r for r in rows if not r.document or r.document in readable_docs][:limit_val]
	unread_count = sum(1 for r in unread_rows if not r.document or r.document in readable_docs)

	sender_ids = list({r.sender for r in visible_rows if r.sender})
	proj_ids = list({r.project for r in visible_rows if r.project})
	sender_names = get_user_full_names_cached(sender_ids) if sender_ids else {}
	proj_names = {}
	if proj_ids:
		for p in frappe.get_all("Wiki Project", filters={"name": ("in", proj_ids)}, fields=["name", "project_name"], limit_page_length=0):
			proj_names[p.name] = p.project_name or p.name

	for r in visible_rows:
		r["sender_name"] = sender_names.get(r.sender, r.sender or "")
		dmeta = readable_docs.get(r.document)
		r["document_title"] = dmeta.title if dmeta else ""
		r["project_name"] = proj_names.get(r.project, r.project) if r.project else "Personal Workspace"
		r["modified"] = str(r.modified)

	payload = {"notifications": visible_rows, "unread_count": int(unread_count or 0)}
	set_cached_notifications(user, limit_val, unread_flag, payload)
	return payload


@frappe.whitelist()
def mark_notification_read(name):
	"""Mark a single notification as read."""
	user = _require_login()
	doc = frappe.get_doc("Wiki Notification", name)
	if doc.recipient != user:
		frappe.throw(_("You do not have permission to update this notification."), frappe.PermissionError)
	if not doc.is_read:
		frappe.db.set_value("Wiki Notification", name, "is_read", 1)
		frappe.db.commit()
		invalidate_notification_cache([user])
	return {"success": True}


@frappe.whitelist()
def mark_all_notifications_read():
	"""Mark all notifications for the current user as read."""
	user = _require_login()
	frappe.db.sql(
		"UPDATE `tabWiki Notification` SET is_read = 1 WHERE recipient = %s AND is_read = 0",
		user,
	)
	frappe.db.commit()
	invalidate_notification_cache([user])
	return {"success": True}


def prune_old_read_notifications(days=90):
	"""Remove read notifications older than `days` to keep table size bounded cleanly."""
	cutoff = frappe.utils.add_days(frappe.utils.now_datetime(), -abs(int(days or 90)))
	frappe.db.sql(
		"DELETE FROM `tabWiki Notification` WHERE is_read = 1 AND modified < %s",
		cutoff,
	)
	frappe.db.commit()
