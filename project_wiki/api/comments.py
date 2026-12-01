import difflib
import json
import re
from bs4 import BeautifulSoup
import frappe
from frappe import _
from project_wiki.api.documents import _assert_doc_write_lock, _get_user_full_names
from project_wiki.api.notifications import create_wiki_notifications, extract_mentioned_users
from project_wiki.permissions import can_comment_doc, can_read_doc, can_review_doc, can_write_doc, get_doc_perm_meta
from project_wiki.project_wiki.doctype.wiki_document.wiki_document import sanitize_wiki_html
from project_wiki.security import enforce_rate_limit


def _require_login():
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Login is required."), frappe.AuthenticationError)
	return user


def _parse_mentioned_users(mentioned_users, doc):
	if not mentioned_users:
		return []
	if isinstance(mentioned_users, str):
		try:
			parsed = json.loads(mentioned_users)
		except ValueError:
			parsed = [x.strip() for x in mentioned_users.split(",") if x.strip()]
	elif isinstance(mentioned_users, (list, tuple, set)):
		parsed = list(mentioned_users)
	else:
		return []

	clean = []
	seen = set()
	for raw in parsed:
		u = str(raw).strip()
		if u and u not in seen:
			seen.add(u)
			clean.append(u)
	if not clean:
		return []
	return [u for u in clean if can_read_doc(doc, u)]


def _get_doc_write_users(doc):
	"""Return all user IDs who have Write permission on doc (active owner + active Write shares + inheriting PM)."""
	candidates = []
	if doc.owner_user:
		candidates.append(doc.owner_user)
	shared_writers = frappe.get_all(
		"Wiki Document Share",
		filters={"document": doc.name, "is_active": 1, "permission_level": "Write"},
		pluck="shared_with",
	)
	for u in shared_writers:
		if u and u not in candidates:
			candidates.append(u)

	if not doc.is_personal and doc.project:
		active = set()
		if candidates:
			active = set(
				frappe.get_all(
					"Wiki Project Member",
					filters={"project": doc.project, "user": ("in", candidates), "still_involved": 1},
					pluck="user",
				)
			)
		resolved = [u for u in candidates if u in active]
		if doc.owner_user and doc.owner_user not in active:
			# Owner left the project -> active project Manager inherits ownership and receives notifications
			mgrs = frappe.get_all(
				"Wiki Project Member",
				filters={"project": doc.project, "still_involved": 1, "wiki_access_level": "Manager"},
				pluck="user",
			)
			for m in mgrs:
				if m and m not in resolved:
					resolved.append(m)
		return resolved
	return candidates


@frappe.whitelist()
def add_comment(document, comment_text, quoted_text="", parent_comment=None, mentioned_users=None):
	"""Add a review comment to a document (available to anyone with Read access or higher)."""
	user = _require_login()
	enforce_rate_limit("add_comment", limit=30, window_sec=60, key_type="user")
	doc = get_doc_perm_meta(document)
	if not can_comment_doc(doc, user):
		frappe.throw(_("You do not have permission to comment on this document."), frappe.PermissionError)

	if not (comment_text or "").strip():
		frappe.throw(_("Comment cannot be empty."))

	if parent_comment:
		parent_doc = frappe.db.get_value("Wiki Document Comment", parent_comment, "document")
		if parent_doc != document:
			frappe.throw(_("Parent comment does not belong to this document."))

	comment = frappe.get_doc({
		"doctype": "Wiki Document Comment",
		"document": document,
		"comment_by": user,
		"quoted_text": (quoted_text or "")[:140],
		"comment_text": comment_text.strip(),
		"parent_comment": parent_comment,
	})
	comment.insert(ignore_permissions=True)

	sender_name = _get_user_full_names([user]).get(user, user)
	mentioned = _parse_mentioned_users(mentioned_users, doc)
	if mentioned:
		create_wiki_notifications(
			recipients=mentioned,
			sender=user,
			document=doc.name,
			project=doc.project,
			notification_type="Mention",
			title=f"{sender_name} mentioned you in a comment on \"{doc.title}\"",
			message=comment.comment_text[:200],
			reference_name=comment.name,
		)
	mentioned_set = set(mentioned)
	comment_recipients = [u for u in _get_doc_write_users(doc) if u != user and u not in mentioned_set]
	if comment_recipients:
		create_wiki_notifications(
			recipients=comment_recipients,
			sender=user,
			document=doc.name,
			project=doc.project,
			notification_type="Comment",
			title=f"{sender_name} commented on \"{doc.title}\"",
			message=comment.comment_text[:200],
			reference_name=comment.name,
		)

	frappe.db.commit()

	return {
		"name": comment.name,
		"comment_by": user,
		"comment_by_name": sender_name,
		"quoted_text": comment.quoted_text,
		"comment_text": comment.comment_text,
		"is_resolved": 0,
		"modified": str(comment.modified),
	}


@frappe.whitelist()
def get_comments(document, limit=200, offset=0):
	"""List comments for a document."""
	user = _require_login()
	doc = get_doc_perm_meta(document)
	if not can_read_doc(doc, user):
		frappe.throw(_("You do not have permission to view comments."), frappe.PermissionError)

	limit_val = max(1, min(int(limit or 200), 500))
	offset_val = max(0, int(offset or 0))

	comments = frappe.get_all(
		"Wiki Document Comment",
		filters={"document": document},
		fields=["name", "comment_by", "quoted_text", "comment_text", "is_resolved", "resolved_by", "parent_comment", "modified"],
		order_by="modified asc",
		limit_start=offset_val,
		limit_page_length=limit_val,
	)
	names = _get_user_full_names([c.get("comment_by") for c in comments])
	for c in comments:
		c["comment_by_name"] = names.get(c["comment_by"], c["comment_by"])
		c["modified"] = str(c["modified"])
	return comments


@frappe.whitelist()
def resolve_comment(name):
	"""Resolve a review comment (owner, project manager, or write user)."""
	user = _require_login()
	comment = frappe.get_doc("Wiki Document Comment", name)
	doc = get_doc_perm_meta(comment.document)
	if not can_write_doc(doc, user):
		frappe.throw(_("Only editors or the document owner can resolve comments."), frappe.PermissionError)

	comment.is_resolved = 1
	comment.resolved_by = user
	comment.save(ignore_permissions=True)
	frappe.db.commit()
	return {"success": True}


@frappe.whitelist()
def suggest_modification(document, summary, proposed_content, proposed_title=None, proposed_content_json=None):
	"""Submit a suggested modification for review (available to Review and Write users)."""
	user = _require_login()
	enforce_rate_limit("suggest_modification", limit=30, window_sec=60, key_type="user")
	doc = get_doc_perm_meta(document)
	if not can_review_doc(doc, user):
		frappe.throw(_("You need Review or Write access to suggest modifications."), frappe.PermissionError)

	if not (summary or "").strip():
		frappe.throw(_("Suggestion summary is required."))

	clean_html = sanitize_wiki_html(proposed_content or "")

	suggestion = frappe.get_doc({
		"doctype": "Wiki Document Suggestion",
		"document": document,
		"suggested_by": user,
		"summary": summary.strip(),
		"proposed_title": (proposed_title or doc.title).strip(),
		"proposed_content": clean_html,
		"proposed_content_json": None,
		"base_version": doc.version or 1,
		"status": "Open",
	})
	suggestion.insert(ignore_permissions=True)

	sender_name = _get_user_full_names([user]).get(user, user)
	write_users = [u for u in _get_doc_write_users(doc) if u != user]
	if write_users:
		create_wiki_notifications(
			recipients=write_users,
			sender=user,
			document=doc.name,
			project=doc.project,
			notification_type="Suggestion",
			title=f"{sender_name} suggested changes on \"{doc.title}\"",
			message=suggestion.summary,
			reference_name=suggestion.name,
		)

	frappe.db.commit()

	return {
		"name": suggestion.name,
		"summary": suggestion.summary,
		"status": suggestion.status,
		"suggested_by": user,
		"suggested_by_name": sender_name,
	}


@frappe.whitelist()
def get_suggestions(document, limit=50, offset=0):
	"""List suggested modifications on a document."""
	user = _require_login()
	doc = get_doc_perm_meta(document)
	if not can_read_doc(doc, user):
		frappe.throw(_("You do not have permission to view suggestions."), frappe.PermissionError)

	limit_val = max(1, min(int(limit or 50), 200))
	offset_val = max(0, int(offset or 0))

	rows = frappe.get_all(
		"Wiki Document Suggestion",
		filters={"document": document},
		fields=[
			"name",
			"suggested_by",
			"summary",
			"proposed_title",
			"proposed_content",
			"base_version",
			"status",
			"reviewed_by",
			"review_note",
			"modified",
		],
		order_by="modified desc",
		limit_start=offset_val,
		limit_page_length=limit_val,
	)
	names = _get_user_full_names([r.get("suggested_by") for r in rows])
	base_versions = list({int(r.base_version) for r in rows if r.get("base_version") and r.get("status") == "Open"})
	base_map = {}
	if base_versions:
		for bv in frappe.get_all(
			"Wiki Document Version",
			filters={"document": document, "version_number": ("in", base_versions)},
			fields=["version_number", "content"],
			limit_page_length=0,
		):
			base_map[int(bv.version_number)] = bv.content or ""

	for r in rows:
		r["suggested_by_name"] = names.get(r["suggested_by"], r["suggested_by"])
		r["base_content"] = base_map.get(int(r.base_version), "") if (r.get("base_version") and r.get("status") == "Open") else ""
		r["modified"] = str(r["modified"])
	return rows


def _extract_html_blocks(html_text):
	soup = BeautifulSoup(html_text or "", "lxml")
	container = soup.body or soup
	blocks = []
	keys = []
	for child in container.contents:
		raw = str(child)
		if not raw.strip():
			continue
		blocks.append(raw)
		norm = re.sub(r"\s+", " ", child.get_text(" ", strip=True) if hasattr(child, "get_text") else str(child)).strip()
		keys.append(norm or raw.strip())
	return blocks, keys


def _build_appended_content(base_html, current_html, proposed_html):
	"""Extract newly added/modified blocks from proposed_html vs base_html (or current_html) and append to current_html."""
	prop_blocks, prop_keys = _extract_html_blocks(proposed_html)
	if not prop_blocks:
		return current_html or ""

	ref_html = base_html if (base_html or "").strip() else (current_html or "")
	_ref_blocks, ref_keys = _extract_html_blocks(ref_html)
	if not ref_keys:
		return (current_html or "") + "".join(prop_blocks)

	sm = difflib.SequenceMatcher(None, ref_keys, prop_keys)
	added = []
	for tag, _i1, _i2, j1, j2 in sm.get_opcodes():
		if tag in ("insert", "replace"):
			added.extend(prop_blocks[j1:j2])

	if not added:
		# Fallback if exact same blocks vs base_html, avoid duplicating existing doc when appending unchanged draft
		if (base_html or "").strip():
			return current_html or ""
		added = prop_blocks

	return (current_html or "") + "".join(added)


@frappe.whitelist()
def review_suggestion(suggestion_name, decision, review_note="", lock_token=None, apply_mode="overwrite"):
	"""Accept (append or overwrite) or Reject a suggested modification (owner, writer, or PM only)."""
	user = _require_login()
	if decision not in ("Accepted", "Rejected"):
		frappe.throw(_("Decision must be Accepted or Rejected."))

	mode = (apply_mode or "overwrite").strip().lower()
	if mode not in ("overwrite", "append"):
		frappe.throw(_("Apply mode must be overwrite or append."))

	sug = frappe.get_doc("Wiki Document Suggestion", suggestion_name)
	frappe.db.sql("SELECT name FROM `tabWiki Document` WHERE name = %s FOR UPDATE", sug.document)
	doc = frappe.get_doc("Wiki Document", sug.document)
	if not can_write_doc(doc, user):
		frappe.throw(_("Only users with Write access or the owner can accept/reject suggestions."), frappe.PermissionError)
	if decision == "Accepted":
		_assert_doc_write_lock(doc.name, user, lock_token=lock_token)

	if sug.status != "Open":
		frappe.throw(_("This suggestion has already been reviewed."))

	prev_mentions = extract_mentioned_users(doc.content) if decision == "Accepted" else set()
	if decision == "Accepted":
		if mode == "append":
			base_html = ""
			if sug.base_version:
				base_html = frappe.db.get_value(
					"Wiki Document Version",
					{"document": doc.name, "version_number": sug.base_version},
					"content",
				) or ""
			doc.content = _build_appended_content(base_html, doc.content or "", sug.proposed_content or "")
			doc.content_json = None
			if (not doc.title or doc.title == "Untitled Document") and sug.proposed_title:
				doc.title = sug.proposed_title
			doc.flags.change_summary = f"Accepted suggestion (Append): {sug.summary}"
		else:
			if sug.proposed_title:
				doc.title = sug.proposed_title
			doc.content = sug.proposed_content
			if sug.proposed_content_json:
				doc.content_json = sug.proposed_content_json
			doc.flags.change_summary = f"Accepted suggestion (Overwrite): {sug.summary}"
		doc.save(ignore_permissions=True)

	sug.status = decision
	sug.reviewed_by = user
	sug.review_note = review_note or ("Appended" if (decision == "Accepted" and mode == "append") else ("Overwrote" if decision == "Accepted" else ""))
	sug.proposed_content_json = None
	sug.save(ignore_permissions=True)

	reviewer_name = _get_user_full_names([user]).get(user, user)
	if decision == "Accepted":
		new_mentions = extract_mentioned_users(doc.content) - prev_mentions
		eligible_mentions = sorted(u for u in new_mentions if u != user and can_read_doc(doc, u))
		if eligible_mentions:
			create_wiki_notifications(
				recipients=eligible_mentions,
				sender=user,
				document=doc.name,
				project=doc.project,
				notification_type="Mention",
				title=f"{reviewer_name} tagged you in \"{doc.title}\"",
				message=f"You were mentioned in {doc.title}",
			)

	if sug.suggested_by and sug.suggested_by != user:
		action_verb = (
			"accepted & appended" if (decision == "Accepted" and mode == "append")
			else ("accepted" if decision == "Accepted" else "rejected")
		)
		create_wiki_notifications(
			recipients=[sug.suggested_by],
			sender=user,
			document=doc.name,
			project=doc.project,
			notification_type="Suggestion Review",
			title=f"{reviewer_name} {action_verb} your suggestion on \"{doc.title}\"",
			message=sug.summary,
			reference_name=sug.name,
		)

	frappe.db.commit()

	return {
		"success": True,
		"status": decision,
		"apply_mode": mode,
		"document_version": doc.version,
		"content": doc.content,
		"title": doc.title,
		"modified": str(doc.modified),
	}
