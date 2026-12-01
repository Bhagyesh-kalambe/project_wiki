import io
import json
import os
import re
import frappe
from frappe import _
from frappe.utils import now_datetime
from PIL import Image, UnidentifiedImageError

from project_wiki.api.docx_export import build_docx_bytes
from project_wiki.api.notifications import create_wiki_notifications, extract_mentioned_users
from project_wiki.cache import (
	bump_perm_epoch,
	get_user_full_names_cached,
	invalidate_notification_cache,
	safe_redis,
)
from project_wiki.permissions import (
	can_manage_shares,
	can_read_doc,
	can_review_doc,
	can_write_doc,
	get_doc_perm_meta,
	get_document_effective_permission,
	get_user_project_access,
	is_admin,
	resolve_document_permission_from_values,
)
from project_wiki.security import enforce_rate_limit, log_wiki_error

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
ALLOWED_PIL_FORMATS = {"PNG", "JPEG", "GIF", "WEBP"}
DOC_LOCK_TTL_SECONDS = 90


def _doc_lock_key(doc_name):
	return frappe.cache().make_key(f"pw_doc_lock:{doc_name}")


def _get_doc_lock_raw(doc_name):
	if not doc_name:
		return None, 0

	def _read(cache):
		key = _doc_lock_key(doc_name)
		raw = cache.get(key)
		if not raw:
			return None, 0
		txt = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
		data = json.loads(txt)
		ttl = cache.ttl(key)
		return data, max(0, int(ttl or 0))

	try:
		res = safe_redis(_read, default=(None, 0))
		return res if res is not None else (None, 0)
	except (ValueError, TypeError):
		return None, 0


def _format_lock_status(doc_name, current_user=None, lock_token=None):
	holder, ttl = _get_doc_lock_raw(doc_name)
	if not holder or not holder.get("user"):
		return {
			"locked": False,
			"locked_by": None,
			"locked_by_name": None,
			"locked_by_me": False,
			"locked_by_same_user_other_tab": False,
			"ttl_seconds": 0,
		}
	holder_user = holder.get("user")
	same_user = bool(current_user and holder_user == current_user)
	token_matches = bool(lock_token and holder.get("session_token") == lock_token)
	return {
		"locked": True,
		"locked_by": holder_user,
		"locked_by_name": holder.get("user_name") or holder_user,
		"locked_by_me": bool(same_user and (not lock_token or token_matches)),
		"locked_by_same_user_other_tab": bool(same_user and lock_token and not token_matches),
		"ttl_seconds": ttl,
	}


def _assert_doc_write_lock(doc_name, user, lock_token=None):
	"""Block writes if another active editor session holds the strict single-editor Redis lock."""
	holder, _ttl = _get_doc_lock_raw(doc_name)
	if not holder or not holder.get("user"):
		return
	holder_user = holder.get("user")
	if holder_user != user:
		frappe.local.response.http_status_code = 423
		frappe.throw(
			_("This document is currently locked for editing by {0}.").format(holder.get("user_name") or holder_user),
			frappe.ValidationError,
		)
	if lock_token and holder.get("session_token") and holder.get("session_token") != lock_token:
		frappe.local.response.http_status_code = 423
		frappe.throw(
			_("You already have this document open for editing in another tab."),
			frappe.ValidationError,
		)


def _require_login():
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Login is required."), frappe.AuthenticationError)
	return user


def _get_user_full_names(user_ids):
	"""Batch-fetch User.full_name via Redis cache + single-query fallback."""
	return get_user_full_names_cached(user_ids)


def _merge_seen_timestamps(target, comments_at=None, suggestions_at=None):
	if comments_at and (not target.get("comments_at") or str(comments_at) > str(target["comments_at"])):
		target["comments_at"] = str(comments_at)
	if suggestions_at and (not target.get("suggestions_at") or str(suggestions_at) > str(target["suggestions_at"])):
		target["suggestions_at"] = str(suggestions_at)


def _get_all_doc_seen_states(user, doc_names=None):
	"""Read per-user document seen timestamps from MariaDB (with Redis fallback/merge)."""
	if not user or user == "Guest":
		return {}

	states = {}
	if doc_names:
		placeholders = ", ".join(["%s"] * len(doc_names))
		rows = frappe.db.sql(
			f"SELECT document, comments_at, suggestions_at FROM `tabWiki Document Seen` "
			f"WHERE user = %s AND document IN ({placeholders})",
			(user, *doc_names),
			as_dict=True,
		)
	else:
		rows = frappe.db.sql(
			"SELECT document, comments_at, suggestions_at FROM `tabWiki Document Seen` WHERE user = %s",
			(user,),
			as_dict=True,
		)
	for r in rows:
		entry = states.setdefault(r.document, {})
		_merge_seen_timestamps(entry, r.comments_at, r.suggestions_at)

	if doc_names and len(doc_names) == 1:
		target_dn = doc_names[0]
		cached_one = safe_redis(lambda cache: cache.hget(f"pw_doc_seen:{user}", target_dn), default=None)
		if isinstance(cached_one, dict):
			entry = states.setdefault(target_dn, {})
			_merge_seen_timestamps(entry, cached_one.get("comments_at"), cached_one.get("suggestions_at"))
	else:
		raw = safe_redis(lambda cache: cache.hgetall(f"pw_doc_seen:{user}") or {}, default={})
		for k, v in raw.items():
			dn = k.decode() if isinstance(k, bytes) else k
			if doc_names and dn not in doc_names:
				continue
			if isinstance(v, dict):
				entry = states.setdefault(dn, {})
				_merge_seen_timestamps(entry, v.get("comments_at"), v.get("suggestions_at"))
	return states


def _get_doc_activity_summary(doc_names, user):
	"""Batch-fetch unresolved/open counts and per-user unseen flags in SQL."""
	if not doc_names:
		return {}
	placeholders = ", ".join(["%s"] * len(doc_names))
	c_rows = frappe.db.sql(
		f"SELECT document, "
		f"SUM(CASE WHEN IFNULL(is_resolved, 0) = 0 THEN 1 ELSE 0 END) AS unres_cnt, "
		f"MAX(CASE WHEN IFNULL(is_resolved, 0) = 0 AND comment_by != %s THEN modified END) AS latest_other_mod "
		f"FROM `tabWiki Document Comment` WHERE document IN ({placeholders}) GROUP BY document",
		(user, *doc_names),
		as_dict=True,
	)
	s_rows = frappe.db.sql(
		f"SELECT document, "
		f"SUM(CASE WHEN status = 'Open' THEN 1 ELSE 0 END) AS open_cnt, "
		f"MAX(CASE WHEN status = 'Open' AND suggested_by != %s THEN modified END) AS latest_other_mod "
		f"FROM `tabWiki Document Suggestion` WHERE document IN ({placeholders}) GROUP BY document",
		(user, *doc_names),
		as_dict=True,
	)
	c_map = {r.document: r for r in c_rows}
	s_map = {r.document: r for r in s_rows}
	seen_map = _get_all_doc_seen_states(user, doc_names)

	summary = {}
	for dn in doc_names:
		c_row = c_map.get(dn)
		s_row = s_map.get(dn)
		seen = seen_map.get(dn) or {}
		seen_c = seen.get("comments_at")
		seen_s = seen.get("suggestions_at")

		latest_c = c_row.latest_other_mod if c_row else None
		latest_s = s_row.latest_other_mod if s_row else None

		summary[dn] = {
			"unresolved_comment_count": int(c_row.unres_cnt or 0) if c_row else 0,
			"open_suggestion_count": int(s_row.open_cnt or 0) if s_row else 0,
			"has_unseen_comment": bool(latest_c and (not seen_c or str(latest_c) > str(seen_c))),
			"has_unseen_suggestion": bool(latest_s and (not seen_s or str(latest_s) > str(seen_s))),
		}
	return summary


@frappe.whitelist()
def get_project_documents(project, space=None, limit=200, offset=0):
	"""Return documents in a project (optionally filtered by space) accessible to the current user."""
	user = _require_login()
	admin = is_admin(user)
	access = "Admin" if admin else get_user_project_access(project, user)
	if not access:
		frappe.throw(_("You do not have access to this project."), frappe.PermissionError)

	filters = {"project": project, "is_personal": 0}
	if space:
		filters["space"] = space

	limit_val = max(1, min(int(limit or 200), 500))
	offset_val = max(0, int(offset or 0))

	docs = frappe.get_all(
		"Wiki Document",
		filters=filters,
		fields=[
			"name",
			"title",
			"project",
			"space",
			"icon",
			"owner_user",
			"is_published",
			"restrict_access",
			"parent_document",
			"sort_order",
			"last_edited_by",
			"version",
			"modified",
		],
		order_by="sort_order asc, modified desc",
		limit_start=offset_val,
		limit_page_length=limit_val,
	)
	if not docs:
		return []

	doc_names = [d["name"] for d in docs]
	share_map = {}
	if not admin:
		share_rows = frappe.get_all(
			"Wiki Document Share",
			filters={"document": ("in", doc_names), "shared_with": user, "is_active": 1},
			fields=["document", "permission_level"],
			limit_page_length=0,
		)
		share_map = {s.document: s.permission_level for s in share_rows}

	owner_names = _get_user_full_names([d.get("owner_user") for d in docs])
	activity_map = _get_doc_activity_summary(doc_names, user)

	active_owners = None
	if access == "Manager":
		owner_ids = list({d.get("owner_user") for d in docs if d.get("owner_user") and d.get("owner_user") != user})
		active_owners = {"Administrator"}
		if owner_ids:
			active_owners.update(
				frappe.get_all(
					"Wiki Project Member",
					filters={"project": project, "user": ("in", owner_ids), "still_involved": 1},
					pluck="user",
				)
			)

	visible = []
	for d in docs:
		owner_uid = d.get("owner_user")
		owner_active = True if (active_owners is None or owner_uid == user or owner_uid in active_owners) else False
		perm = resolve_document_permission_from_values(
			is_personal=0,
			owner_user=owner_uid,
			project=d.get("project"),
			is_published=d.get("is_published"),
			restrict_access=d.get("restrict_access"),
			user=user,
			proj_access=access,
			share_perm=share_map.get(d["name"]),
			admin=admin,
			owner_active=owner_active,
		)
		if perm:
			is_owner = owner_uid == user
			is_unrestricted_or_inherited_mgr = access == "Manager" and (
				not frappe.utils.cint(d.get("restrict_access")) or not owner_active
			)
			act = activity_map.get(d["name"], {})
			d["effective_permission"] = perm
			d["can_share"] = bool(admin or is_owner or is_unrestricted_or_inherited_mgr)
			d["can_delete"] = perm in ("Admin", "Owner", "Manager")
			d["owner_name"] = owner_names.get(d.get("owner_user"), d.get("owner_user"))
			d["unresolved_comment_count"] = act.get("unresolved_comment_count", 0)
			d["open_suggestion_count"] = act.get("open_suggestion_count", 0)
			d["has_unseen_comment"] = act.get("has_unseen_comment", False)
			d["has_unseen_suggestion"] = act.get("has_unseen_suggestion", False)
			visible.append(d)

	return visible


@frappe.whitelist()
def get_personal_documents(limit=200, offset=0):
	"""Return current user's private personal documents."""
	user = _require_login()
	limit_val = max(1, min(int(limit or 200), 500))
	offset_val = max(0, int(offset or 0))
	docs = frappe.get_all(
		"Wiki Document",
		filters={"is_personal": 1, "owner_user": user},
		fields=[
			"name",
			"title",
			"icon",
			"owner_user",
			"is_personal",
			"parent_document",
			"sort_order",
			"last_edited_by",
			"version",
			"modified",
		],
		order_by="sort_order asc, modified desc",
		limit_start=offset_val,
		limit_page_length=limit_val,
	)
	activity_map = _get_doc_activity_summary([d["name"] for d in docs], user)
	for d in docs:
		act = activity_map.get(d["name"], {})
		d["can_share"] = True
		d["can_delete"] = True
		d["unresolved_comment_count"] = act.get("unresolved_comment_count", 0)
		d["open_suggestion_count"] = act.get("open_suggestion_count", 0)
		d["has_unseen_comment"] = act.get("has_unseen_comment", False)
		d["has_unseen_suggestion"] = act.get("has_unseen_suggestion", False)
	return docs


@frappe.whitelist()
def get_shared_with_me():
	"""Return all documents explicitly shared with the current user (excluding ex-project memberships)."""
	user = _require_login()
	shares = frappe.get_all(
		"Wiki Document Share",
		filters={"shared_with": user, "is_active": 1},
		fields=["document", "permission_level", "shared_by", "modified"],
		limit_page_length=0,
	)
	if not shares:
		return []

	share_map = {s.document: s for s in shares}
	docs = frappe.get_all(
		"Wiki Document",
		filters={"name": ("in", list(share_map.keys()))},
		fields=[
			"name",
			"title",
			"icon",
			"project",
			"space",
			"owner_user",
			"is_personal",
			"version",
			"modified",
		],
		order_by="modified desc",
		limit_page_length=0,
	)
	if not docs:
		return []

	admin = is_admin(user)
	active_projects = set()
	if not admin:
		active_projects = set(
			frappe.get_all(
				"Wiki Project Member",
				filters={"user": user, "still_involved": 1},
				pluck="project",
			)
		)

	user_names = _get_user_full_names(
		[d.get("owner_user") for d in docs] + [share_map.get(d["name"], {}).get("shared_by") for d in docs]
	)
	activity_map = _get_doc_activity_summary([d["name"] for d in docs], user)

	visible = []
	for d in docs:
		if not d.get("is_personal") and not admin and d.get("project") not in active_projects:
			continue
		s = share_map.get(d["name"], {})
		act = activity_map.get(d["name"], {})
		d["permission_level"] = s.get("permission_level", "Read")
		d["shared_by"] = s.get("shared_by")
		d["shared_by_name"] = user_names.get(d["shared_by"], d["shared_by"])
		d["owner_name"] = user_names.get(d["owner_user"], d["owner_user"])
		d["unresolved_comment_count"] = act.get("unresolved_comment_count", 0)
		d["open_suggestion_count"] = act.get("open_suggestion_count", 0)
		d["has_unseen_comment"] = act.get("has_unseen_comment", False)
		d["has_unseen_suggestion"] = act.get("has_unseen_suggestion", False)
		visible.append(d)
	return visible


def _get_doc_seen_state(user, doc_name):
	"""Read per-user seen timestamps for comments & suggestions on a document."""
	if not user or user == "Guest" or not doc_name:
		return {}
	return _get_all_doc_seen_states(user, [doc_name]).get(doc_name, {})


def _set_doc_seen_timestamp(user, doc_name, kind, seen_ts):
	"""Persist per-user seen timestamp in MariaDB and mirror into Redis cache."""
	col = "comments_at" if kind == "comments" else "suggestions_at"
	existing_name = frappe.db.get_value("Wiki Document Seen", {"user": user, "document": doc_name}, "name")
	if existing_name:
		frappe.db.set_value("Wiki Document Seen", existing_name, col, seen_ts, update_modified=True)
	else:
		seen_doc = frappe.get_doc({
			"doctype": "Wiki Document Seen",
			"user": user,
			"document": doc_name,
			col: seen_ts,
		})
		seen_doc.insert(ignore_permissions=True)

	def _sync_seen_redis(cache):
		hkey = f"pw_doc_seen:{user}"
		prev = cache.hget(hkey, doc_name)
		state = dict(prev) if isinstance(prev, dict) else {}
		state[col] = seen_ts
		cache.hset(hkey, doc_name, state)
		cache.expire(cache.make_key(hkey), 30 * 86400)

	safe_redis(_sync_seen_redis)


@frappe.whitelist()
def mark_doc_activity_seen(name, kind):
	"""Mark comments, suggestions, or document mentions on a document as seen by the current user."""
	user = _require_login()
	if kind not in ("comments", "suggestions", "doc_mentions"):
		frappe.throw(_("Invalid activity kind."))

	doc = get_doc_perm_meta(name)
	if not can_read_doc(doc, user):
		frappe.throw(_("You do not have permission to view this document."), frappe.PermissionError)

	seen_ts = None
	if kind == "doc_mentions":
		frappe.db.sql(
			"UPDATE `tabWiki Notification` SET is_read = 1 "
			"WHERE recipient = %s AND document = %s AND is_read = 0 "
			"AND notification_type = 'Mention' AND IFNULL(reference_name, '') = ''",
			(user, doc.name),
		)
	else:
		if kind == "comments":
			latest = frappe.db.sql(
				"SELECT MAX(modified) FROM `tabWiki Document Comment` WHERE document = %s AND IFNULL(is_resolved, 0) = 0",
				doc.name,
			)[0][0]
		else:
			latest = frappe.db.sql(
				"SELECT MAX(modified) FROM `tabWiki Document Suggestion` WHERE document = %s AND status = 'Open'",
				doc.name,
			)[0][0]
		seen_ts = str(latest or frappe.utils.now_datetime())
		_set_doc_seen_timestamp(user, doc.name, kind, seen_ts)

		if kind == "comments":
			frappe.db.sql(
				"UPDATE `tabWiki Notification` SET is_read = 1 "
				"WHERE recipient = %s AND document = %s AND is_read = 0 "
				"AND (notification_type = 'Comment' OR (notification_type = 'Mention' AND IFNULL(reference_name, '') != ''))",
				(user, doc.name),
			)
		else:
			frappe.db.sql(
				"UPDATE `tabWiki Notification` SET is_read = 1 "
				"WHERE recipient = %s AND document = %s AND is_read = 0 "
				"AND notification_type IN ('Suggestion', 'Suggestion Review')",
				(user, doc.name),
			)
	frappe.db.commit()
	invalidate_notification_cache([user])
	return {"success": True, "seen_at": seen_ts}


def _broadcast_doc_lock(doc_name, status):
	"""Notify active viewers of this document over Redis Socket.IO when lock ownership changes."""
	try:
		frappe.publish_realtime(
			"pw_doc_lock_changed",
			{
				"document": doc_name,
				"locked": bool(status.get("locked")),
				"locked_by": status.get("locked_by"),
				"locked_by_name": status.get("locked_by_name"),
			},
			doctype="Wiki Document",
			docname=doc_name,
			after_commit=False,
		)
	except Exception:
		pass


@frappe.whitelist()
def acquire_document_lock(name, lock_token=None):
	"""Acquire or renew the strict single-editor Redis lock for a document."""
	user = _require_login()
	doc = get_doc_perm_meta(name)
	if not can_write_doc(doc, user):
		frappe.throw(_("You do not have Write permission on this document."), frappe.PermissionError)

	token = (lock_token or "").strip() or frappe.generate_hash(length=16)
	user_name = _get_user_full_names([user]).get(user, user)
	now_str = str(now_datetime())
	payload = json.dumps({
		"user": user,
		"user_name": user_name,
		"session_token": token,
		"acquired_at": now_str,
		"heartbeat_at": now_str,
	})
	key = _doc_lock_key(doc.name)
	redis_unavailable = object()

	set_nx = safe_redis(lambda cache: bool(cache.set(key, payload, nx=True, ex=DOC_LOCK_TTL_SECONDS)), default=redis_unavailable)
	if set_nx is redis_unavailable:
		# Graceful fallback if Redis is restarting: allow editing protected by MariaDB FOR UPDATE row lock
		return {
			"locked": True,
			"locked_by": user,
			"locked_by_name": user_name,
			"locked_by_me": True,
			"locked_by_same_user_other_tab": False,
			"ttl_seconds": DOC_LOCK_TTL_SECONDS,
			"acquired": True,
			"lock_token": token,
		}

	if set_nx:
		status = _format_lock_status(doc.name, current_user=user, lock_token=token)
		status["acquired"] = True
		status["lock_token"] = token
		_broadcast_doc_lock(doc.name, status)
		return status

	holder, _ttl = _get_doc_lock_raw(doc.name)
	if holder and holder.get("user") == user and holder.get("session_token") == token:
		payload = json.dumps({
			"user": user,
			"user_name": user_name,
			"session_token": token,
			"acquired_at": holder.get("acquired_at") or now_str,
			"heartbeat_at": now_str,
		})
		safe_redis(lambda cache: cache.set(key, payload, ex=DOC_LOCK_TTL_SECONDS))
		status = _format_lock_status(doc.name, current_user=user, lock_token=token)
		status["acquired"] = True
		status["lock_token"] = token
		return status

	# Auto-evict stale lock if previous holder lost Write permission (e.g. share revoked or ex-member)
	if holder and holder.get("user") and not can_write_doc(doc, holder.get("user")):
		evicted_nx = safe_redis(
			lambda cache: (cache.delete(key), bool(cache.set(key, payload, nx=True, ex=DOC_LOCK_TTL_SECONDS)))[1],
			default=False,
		)
		if evicted_nx:
			status = _format_lock_status(doc.name, current_user=user, lock_token=token)
			status["acquired"] = True
			status["lock_token"] = token
			_broadcast_doc_lock(doc.name, status)
			return status

	status = _format_lock_status(doc.name, current_user=user, lock_token=token)
	status["acquired"] = False
	status["lock_token"] = token
	return status


@frappe.whitelist()
def heartbeat_document_lock(name, lock_token):
	"""Renew active single-editor lock TTL if caller still holds the lock, else report current holder."""
	user = _require_login()
	doc = get_doc_perm_meta(name)
	if not can_read_doc(doc, user):
		frappe.throw(_("You do not have permission to view this document."), frappe.PermissionError)

	token = (lock_token or "").strip()
	holder, _ttl = _get_doc_lock_raw(doc.name)
	if holder and holder.get("user") == user and holder.get("session_token") == token:
		if can_write_doc(doc, user):
			user_name = _get_user_full_names([user]).get(user, user)
			payload = json.dumps({
				"user": user,
				"user_name": user_name,
				"session_token": token,
				"acquired_at": holder.get("acquired_at") or str(now_datetime()),
				"heartbeat_at": str(now_datetime()),
			})
			safe_redis(lambda cache: cache.set(_doc_lock_key(doc.name), payload, ex=DOC_LOCK_TTL_SECONDS))
			status = _format_lock_status(doc.name, current_user=user, lock_token=token)
			status["acquired"] = True
			return status
		# Holder lost Write permission; release immediately so authorized writers aren't blocked
		safe_redis(lambda cache: cache.delete(_doc_lock_key(doc.name)))
		_broadcast_doc_lock(doc.name, {"locked": False})

	status = _format_lock_status(doc.name, current_user=user, lock_token=token)
	status["acquired"] = False
	return status


@frappe.whitelist()
def release_document_lock(name, lock_token=None):
	"""Release the active single-editor lock if owned by the caller session."""
	user = _require_login()
	holder, _ttl = _get_doc_lock_raw(name)
	if not holder:
		return {"success": True, "released": False}

	token = (lock_token or "").strip()
	if holder.get("user") == user and (not token or holder.get("session_token") == token):
		safe_redis(lambda cache: cache.delete(_doc_lock_key(name)))
		_broadcast_doc_lock(name, {"locked": False})
		return {"success": True, "released": True}
	return {"success": True, "released": False}


@frappe.whitelist()
def get_document_lock_status(name, lock_token=None):
	"""Return live Redis edit-lock / presence status for a document."""
	user = _require_login()
	doc = get_doc_perm_meta(name)
	if not can_read_doc(doc, user):
		frappe.throw(_("You do not have permission to view this document."), frappe.PermissionError)
	return _format_lock_status(doc.name, current_user=user, lock_token=lock_token)


@frappe.whitelist()
def get_document(name, lock_token=None):
	"""Fetch a single Wiki Document along with caller's capabilities."""
	user = _require_login()
	doc = frappe.get_doc("Wiki Document", name)

	perm = get_document_effective_permission(doc, user)
	if not perm:
		frappe.throw(_("You do not have permission to view this document."), frappe.PermissionError)

	seen = _get_doc_seen_state(user, doc.name)
	seen_comments_at = seen.get("comments_at")
	seen_suggestions_at = seen.get("suggestions_at")

	c_unseen_expr = (
		"SUM(CASE WHEN IFNULL(is_resolved, 0) = 0 AND comment_by != %s AND modified > %s THEN 1 ELSE 0 END)"
		if seen_comments_at
		else "SUM(CASE WHEN IFNULL(is_resolved, 0) = 0 AND comment_by != %s THEN 1 ELSE 0 END)"
	)
	c_params = (user, seen_comments_at, doc.name) if seen_comments_at else (user, doc.name)
	c_stats = frappe.db.sql(
		f"SELECT COUNT(*) AS total_cnt, "
		f"SUM(CASE WHEN IFNULL(is_resolved, 0) = 0 THEN 1 ELSE 0 END) AS unres_cnt, "
		f"{c_unseen_expr} AS unseen_cnt "
		f"FROM `tabWiki Document Comment` WHERE document = %s",
		c_params,
		as_dict=True,
	)[0]

	s_unseen_expr = (
		"SUM(CASE WHEN status = 'Open' AND suggested_by != %s AND modified > %s THEN 1 ELSE 0 END)"
		if seen_suggestions_at
		else "SUM(CASE WHEN status = 'Open' AND suggested_by != %s THEN 1 ELSE 0 END)"
	)
	s_params = (user, seen_suggestions_at, doc.name) if seen_suggestions_at else (user, doc.name)
	s_stats = frappe.db.sql(
		f"SELECT COUNT(*) AS total_cnt, "
		f"SUM(CASE WHEN status = 'Open' THEN 1 ELSE 0 END) AS open_cnt, "
		f"{s_unseen_expr} AS unseen_cnt "
		f"FROM `tabWiki Document Suggestion` WHERE document = %s",
		s_params,
		as_dict=True,
	)[0]

	has_unread_doc_mention = bool(
		frappe.db.sql(
			"SELECT 1 FROM `tabWiki Notification` WHERE recipient = %s AND document = %s "
			"AND is_read = 0 AND notification_type = 'Mention' AND IFNULL(reference_name, '') = '' LIMIT 1",
			(user, doc.name),
		)
	)

	return {
		"name": doc.name,
		"title": doc.title,
		"project": doc.project,
		"space": doc.space,
		"icon": doc.icon or "",
		"content": doc.content or "",
		"owner_user": doc.owner_user,
		"owner_name": _get_user_full_names([doc.owner_user]).get(doc.owner_user, doc.owner_user),
		"is_personal": doc.is_personal,
		"is_published": doc.is_published,
		"restrict_access": frappe.utils.cint(doc.get("restrict_access")),
		"last_edited_by": doc.last_edited_by,
		"version": doc.version,
		"parent_document": doc.parent_document,
		"modified": str(doc.modified),
		"effective_permission": perm,
		"can_write": perm in ("Admin", "Owner", "Manager", "Editor", "Contributor", "Write"),
		"can_review": perm in ("Admin", "Owner", "Manager", "Editor", "Contributor", "Write", "Review"),
		"can_comment": True,
		"can_share": can_manage_shares(doc, user),
		"can_delete": perm in ("Admin", "Owner", "Manager"),
		"comment_count": int(c_stats.total_cnt or 0),
		"unresolved_comment_count": int(c_stats.unres_cnt or 0),
		"suggestion_count": int(s_stats.total_cnt or 0),
		"open_suggestion_count": int(s_stats.open_cnt or 0),
		"unseen_comment_count": int(c_stats.unseen_cnt or 0),
		"unseen_suggestion_count": int(s_stats.unseen_cnt or 0),
		"has_unread_doc_mention": has_unread_doc_mention,
		"lock": _format_lock_status(doc.name, current_user=user, lock_token=lock_token),
	}


@frappe.whitelist()
def save_document(
	name=None,
	title=None,
	content=None,
	content_json=None,
	project=None,
	space=None,
	is_personal=0,
	is_published=1,
	restrict_access=1,
	parent_document=None,
	icon="",
	change_summary=None,
	create_version=1,
	expected_modified=None,
	force=0,
	lock_token=None,
):
	"""Create or update a Wiki Document with row locking, optimistic concurrency, and strict permission validation."""
	user = _require_login()
	enforce_rate_limit("save_document", limit=60, window_sec=60, key_type="user")
	is_personal_flag = 1 if int(is_personal or 0) else 0
	create_ver_flag = 1 if int(create_version if create_version is not None else 1) else 0

	prev_mentions = set()
	if name:
		# Acquire InnoDB row lock BEFORE loading doc to serialize concurrent writes and prevent MariaDB 1020
		locked = frappe.db.sql(
			"SELECT name, version, modified, last_edited_by FROM `tabWiki Document` WHERE name = %s FOR UPDATE",
			name,
			as_dict=True,
		)
		if not locked:
			frappe.throw(_("Document {0} not found.").format(name), frappe.DoesNotExistError)

		doc = frappe.get_doc("Wiki Document", name)
		if not can_write_doc(doc, user):
			frappe.throw(_("You do not have Write permission on this document."), frappe.PermissionError)
		_assert_doc_write_lock(doc.name, user, lock_token=lock_token)
		prev_mentions = extract_mentioned_users(doc.content)

		if expected_modified and not int(force or 0):
			if str(locked[0].modified) != str(expected_modified):
				# If this exact session holds the strict write lock AND no other user modified the doc, never trigger a self-409
				holder, _ttl = _get_doc_lock_raw(doc.name)
				same_active_editor = bool(
					lock_token
					and holder
					and holder.get("user") == user
					and holder.get("session_token") == str(lock_token).strip()
					and (not locked[0].last_edited_by or locked[0].last_edited_by == user)
				)
				if not same_active_editor:
					frappe.local.response.http_status_code = 409
					frappe.throw(
						_("This document was modified by {0} (Version {1}). Please reload before saving.").format(
							locked[0].last_edited_by or "another user",
							locked[0].version,
						),
						frappe.TimestampMismatchError,
					)

		new_title = (title.strip() or "Untitled Document") if title is not None else doc.title
		new_content = content if content is not None else doc.content
		new_space = space if (space is not None and not doc.is_personal) else doc.space
		new_icon = icon if icon is not None else doc.icon
		new_published = (1 if int(is_published) else 0) if is_published is not None else doc.is_published

		fields_unchanged = (
			new_title == doc.title
			and (new_content or "") == (doc.content or "")
			and new_space == doc.space
			and (new_icon or "") == (doc.icon or "")
			and int(new_published or 0) == int(doc.is_published or 0)
		)

		if fields_unchanged:
			if not create_ver_flag:
				return {
					"name": doc.name,
					"title": doc.title,
					"version": doc.version,
					"modified": str(doc.modified),
					"version_created": False,
				}
			# Check if an earlier auto-save left unversioned changes vs the latest version snapshot
			latest = frappe.db.sql(
				"""
				SELECT title, content FROM `tabWiki Document Version`
				WHERE document = %s ORDER BY version_number DESC LIMIT 1
				""",
				doc.name,
				as_dict=True,
			)
			if latest and (new_title or "").strip() == (latest[0].title or "").strip() and (new_content or "") == (latest[0].content or ""):
				return {
					"name": doc.name,
					"title": doc.title,
					"version": doc.version,
					"modified": str(doc.modified),
					"version_created": False,
				}

		if title is not None:
			doc.title = new_title
		if content is not None:
			doc.content = content
		# HTML is the single source of truth; avoid storing duplicate ProseMirror JSON blobs
		doc.content_json = None
		if space is not None and not doc.is_personal:
			doc.space = space
		if icon is not None:
			doc.icon = icon
		if is_published is not None:
			doc.is_published = new_published
		if not create_ver_flag:
			doc.flags.skip_version_snapshot = True
		if change_summary:
			doc.flags.change_summary = change_summary
		doc.save(ignore_permissions=True)
		version_created = bool(create_ver_flag and not getattr(doc.flags, "no_version_change", False))
	else:
		if not is_personal_flag:
			if not project:
				frappe.throw(_("Project is required for project documents."))
			access = get_user_project_access(project, user)
			if access not in ("Admin", "Manager", "Editor", "Contributor"):
				frappe.throw(_("You do not have permission to create documents in this project."), frappe.PermissionError)
			if not space:
				space = (
					frappe.db.get_value("Wiki Space", {"project": project, "is_default": 1}, "name")
					or frappe.db.get_value("Wiki Space", {"project": project}, "name")
				)

		doc = frappe.get_doc({
			"doctype": "Wiki Document",
			"title": (title or "Untitled Document").strip(),
			"content": content or "",
			"content_json": None,
			"project": None if is_personal_flag else project,
			"space": None if is_personal_flag else space,
			"is_personal": is_personal_flag,
			"is_published": 1 if int(is_published if is_published is not None else 1) else 0,
			"restrict_access": 1 if is_personal_flag else (1 if int(restrict_access if restrict_access is not None else 1) else 0),
			"owner_user": user,
			"parent_document": parent_document,
			"icon": icon or "",
		})
		doc.insert(ignore_permissions=True)
		version_created = True

	new_mentions = extract_mentioned_users(doc.content) - prev_mentions
	if new_mentions:
		eligible_mentions = sorted(u for u in new_mentions if u != user and can_read_doc(doc, u))
		if eligible_mentions:
			sender_name = _get_user_full_names([user]).get(user, user)
			create_wiki_notifications(
				recipients=eligible_mentions,
				sender=user,
				document=doc.name,
				project=doc.project,
				notification_type="Mention",
				title=f"{sender_name} tagged you in \"{doc.title}\"",
				message=f"You were mentioned in {doc.title}",
			)

	frappe.db.commit()
	return {
		"name": doc.name,
		"title": doc.title,
		"version": doc.version,
		"modified": str(doc.modified),
		"version_created": version_created,
	}


@frappe.whitelist()
def delete_document(name):
	"""Delete a document and all associated records/files (owner, project manager, or system manager only)."""
	user = _require_login()
	enforce_rate_limit("delete_document", limit=20, window_sec=60, key_type="user")
	doc = frappe.get_doc("Wiki Document", name)
	perm = get_document_effective_permission(doc, user)
	if perm not in ("Admin", "Owner", "Manager"):
		frappe.throw(_("Only the document owner or project manager can delete this document."), frappe.PermissionError)

	for file_name in frappe.get_all(
		"File",
		filters={"attached_to_doctype": "Wiki Document", "attached_to_name": name},
		pluck="name",
	):
		frappe.delete_doc("File", file_name, force=True, ignore_permissions=True)

	frappe.db.delete("Wiki Document Share", {"document": name})
	frappe.db.delete("Wiki Document Comment", {"document": name})
	frappe.db.delete("Wiki Document Suggestion", {"document": name})
	frappe.db.delete("Wiki Document Version", {"document": name})
	frappe.db.delete("Wiki Notification", {"document": name})
	frappe.db.delete("Wiki Document Seen", {"document": name})
	safe_redis(lambda cache: cache.delete(_doc_lock_key(name)))
	_broadcast_doc_lock(name, {"locked": False})
	bump_perm_epoch()

	for child_name in frappe.get_all("Wiki Document", filters={"parent_document": name}, pluck="name"):
		frappe.db.set_value("Wiki Document", child_name, "parent_document", doc.parent_document)

	doc.delete(ignore_permissions=True)
	frappe.db.commit()
	return {"success": True}


@frappe.whitelist()
def get_document_versions(name, limit=50, offset=0):
	"""Return paginated version history metadata for a document (content loaded on demand)."""
	user = _require_login()
	doc = get_doc_perm_meta(name)
	if not can_read_doc(doc, user):
		frappe.throw(_("You do not have permission to view this document."), frappe.PermissionError)

	limit_val = max(1, min(int(limit or 50), 200))
	offset_val = max(0, int(offset or 0))

	versions = frappe.get_all(
		"Wiki Document Version",
		filters={"document": name},
		fields=["name", "version_number", "title", "edited_by", "change_summary", "modified"],
		order_by="version_number desc",
		limit_start=offset_val,
		limit_page_length=limit_val,
	)
	editor_names = _get_user_full_names([v.get("edited_by") for v in versions])
	for v in versions:
		v["edited_by_name"] = editor_names.get(v.get("edited_by"), v.get("edited_by"))
		v["modified"] = str(v["modified"])
	return versions


@frappe.whitelist()
def get_document_version_content(name, version_name):
	"""Fetch full HTML snapshot for a specific version on demand."""
	user = _require_login()
	doc = get_doc_perm_meta(name)
	if not can_read_doc(doc, user):
		frappe.throw(_("You do not have permission to view this document."), frappe.PermissionError)

	ver = frappe.get_doc("Wiki Document Version", version_name)
	if ver.document != doc.name:
		frappe.throw(_("Version does not belong to this document."))

	return {
		"name": ver.name,
		"version_number": ver.version_number,
		"title": ver.title or doc.title,
		"content": ver.content or "",
		"edited_by": ver.edited_by,
		"edited_by_name": _get_user_full_names([ver.edited_by]).get(ver.edited_by, ver.edited_by),
		"change_summary": ver.change_summary or "",
		"modified": str(ver.modified),
	}


@frappe.whitelist()
def restore_document_version(name, version_name, lock_token=None):
	"""Restore a previous version snapshot (Write permission required)."""
	user = _require_login()
	frappe.db.sql("SELECT name FROM `tabWiki Document` WHERE name = %s FOR UPDATE", name)
	doc = frappe.get_doc("Wiki Document", name)
	if not can_write_doc(doc, user):
		frappe.throw(_("You do not have Write permission on this document."), frappe.PermissionError)
	_assert_doc_write_lock(doc.name, user, lock_token=lock_token)

	ver = frappe.get_doc("Wiki Document Version", version_name)
	if ver.document != doc.name:
		frappe.throw(_("Version does not belong to this document."))

	if ver.title:
		doc.title = ver.title
	doc.content = ver.content or ""
	doc.content_json = ver.content_json
	doc.flags.change_summary = f"Restored from v{ver.version_number}"
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	return {
		"name": doc.name,
		"version": doc.version,
		"title": doc.title,
		"content": doc.content,
		"modified": str(doc.modified),
	}


@frappe.whitelist()
def upload_image(document=None):
	"""Safely upload a validated raster image attached privately to a writable Wiki Document."""
	user = _require_login()
	enforce_rate_limit("upload_image", limit=20, window_sec=60, key_type="user")

	if document:
		doc = frappe.get_doc("Wiki Document", document)
		if not can_write_doc(doc, user):
			frappe.throw(_("You do not have Write permission on this document."), frappe.PermissionError)
	else:
		# Allow only users who can write in at least one project or own a personal workspace
		if not is_admin(user):
			has_write_proj = frappe.db.exists(
				"Wiki Project Member",
				{"user": user, "still_involved": 1, "wiki_access_level": ("in", ["Manager", "Editor", "Contributor"])},
			)
			has_personal = frappe.db.exists("Wiki Document", {"owner_user": user, "is_personal": 1})
			if not has_write_proj and not has_personal:
				frappe.throw(_("You do not have permission to upload images."), frappe.PermissionError)

	req = getattr(frappe, "request", None) or getattr(frappe.local, "request", None)
	files = getattr(req, "files", None) or {}
	if "file" not in files:
		frappe.throw(_("No file uploaded."))

	uploaded = files["file"]
	raw_name = os.path.basename(uploaded.filename or "image.png")
	ext = os.path.splitext(raw_name)[1].lower()
	if ext not in ALLOWED_IMAGE_EXTS:
		frappe.throw(_("Only PNG, JPG, GIF, and WEBP images are allowed."))

	# Read bounded stream to prevent OOM DoS on huge uploads
	content = uploaded.stream.read(MAX_UPLOAD_BYTES + 1)
	if not content:
		frappe.throw(_("Uploaded file is empty."))
	if len(content) > MAX_UPLOAD_BYTES:
		frappe.throw(_("Image exceeds maximum allowed size of 10 MB."))

	try:
		with Image.open(io.BytesIO(content)) as img:
			fmt = (img.format or "").upper()
			img.verify()
		if fmt not in ALLOWED_PIL_FORMATS:
			frappe.throw(_("Unsupported or invalid image format."))
	except (UnidentifiedImageError, OSError, ValueError) as exc:
		log_wiki_error(
			source="documents.upload_image",
			description="Rejected invalid or corrupted image upload",
			exc=exc,
			context={"document": document or "", "filename": raw_name[:80]},
			level="WARNING",
			include_traceback=False,
		)
		frappe.throw(_("Uploaded file is not a valid image."))

	from frappe.utils.file_manager import save_file

	# Store private & attached to Wiki Document when document is known so Frappe checks doc permissions
	is_private = 1 if document else 1
	file_doc = save_file(
		raw_name,
		content,
		"Wiki Document" if document else None,
		document or None,
		is_private=is_private,
		decode=False,
	)
	frappe.db.commit()
	return {"file_url": file_doc.file_url, "file_name": file_doc.file_name}


@frappe.whitelist()
def download_docx(name):
	"""Download a Wiki Document as a valid .docx file (Read permission required)."""
	user = _require_login()
	enforce_rate_limit("download_docx", limit=15, window_sec=60, key_type="user")
	doc = frappe.get_doc("Wiki Document", name)
	if not can_read_doc(doc, user):
		frappe.throw(_("You do not have permission to download this document."), frappe.PermissionError)

	owner_name = _get_user_full_names([doc.owner_user]).get(doc.owner_user, doc.owner_user)
	scope = "Personal Workspace" if doc.is_personal else (doc.project or "Project")
	meta_line = f"{scope} · Version {doc.version or 1} · Owner: {owner_name}"
	try:
		docx_bytes = build_docx_bytes(
			title=doc.title,
			html=doc.content or "",
			meta_line=meta_line,
			document_name=doc.name,
			user=user,
		)
	except Exception as exc:
		log_wiki_error(
			source="documents.download_docx",
			description="Failed to build .docx export for document",
			exc=exc,
			context={"document": doc.name},
			level="ERROR",
			include_traceback=True,
		)
		frappe.throw(_("Unable to generate Word export right now. Please try again."))

	safe_title = re.sub(r"[^A-Za-z0-9._-]+", "_", (doc.title or "document").strip()).strip("._") or "document"
	frappe.local.response.filename = f"{safe_title}.docx"
	frappe.local.response.filecontent = docx_bytes
	frappe.local.response.type = "download"
