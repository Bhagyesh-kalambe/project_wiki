import io
import frappe
from frappe.tests.utils import FrappeTestCase
from PIL import Image
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from project_wiki.api.comments import (
	add_comment,
	get_comments,
	get_suggestions,
	resolve_comment,
	review_suggestion,
	suggest_modification,
)
from project_wiki.api.documents import (
	acquire_document_lock,
	delete_document,
	download_docx,
	get_document,
	get_document_lock_status,
	get_document_version_content,
	get_document_versions,
	get_personal_documents,
	get_project_documents,
	get_shared_with_me,
	heartbeat_document_lock,
	mark_doc_activity_seen,
	release_document_lock,
	restore_document_version,
	save_document,
	upload_image,
)
from project_wiki.api.notifications import (
	get_mentionable_users,
	get_my_notifications,
	mark_all_notifications_read,
	mark_notification_read,
)
from project_wiki.api.projects import create_space, get_my_projects, get_project_details, get_project_members
from project_wiki.api.sharing import (
	get_document_shares,
	get_member_permissions_matrix,
	get_shareable_users,
	revoke_share,
	set_document_visibility,
	share_document,
	update_share_permission,
)


def _ensure_test_user(email, first_name, roles=None):
	if not frappe.db.exists("User", email):
		doc = frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": first_name,
			"enabled": 1,
			"user_type": "Website User",
			"send_welcome_email": 0,
			"roles": [{"role": r} for r in (roles or ["Knowledge Base Contributor"])],
		})
		doc.flags.ignore_password_policy = True
		doc.insert(ignore_permissions=True)
	return email


def _make_png_bytes():
	buf = io.BytesIO()
	Image.new("RGB", (4, 4), color=(37, 99, 235)).save(buf, format="PNG")
	return buf.getvalue()


class TestProjectWiki(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.pm_user = _ensure_test_user("pw_test_pm@example.com", "PM User", ["Desk User", "Knowledge Base Editor"])
		cls.dev_user = _ensure_test_user("pw_test_dev@example.com", "Dev User", ["Desk User", "Knowledge Base Contributor"])
		cls.viewer_user = _ensure_test_user("pw_test_viewer@example.com", "Viewer User", ["Desk User", "Knowledge Base Contributor"])
		cls.outsider_user = _ensure_test_user("pw_test_outsider@example.com", "Outsider User", ["Desk User", "Knowledge Base Contributor"])

		for code, name, ext_id in [
			("PW-TEST-ALPHA", "Alpha Wiki Project", 990001),
			("PW-TEST-BETA", "Beta Wiki Project", 990002),
		]:
			if not frappe.db.exists("Wiki Project", code):
				frappe.get_doc({
					"doctype": "Wiki Project",
					"project_code": code,
					"project_name": name,
					"external_project_id": ext_id,
					"vertical": "COE",
					"phase": "Development",
					"oic_name": "Test OIC Officer",
					"is_active": 1,
				}).insert(ignore_permissions=True)

		memberships = [
			("PW-TEST-ALPHA", cls.pm_user, 9901, "PM", "Manager", "990001:9901:1"),
			("PW-TEST-ALPHA", cls.dev_user, 9902, "Developer", "Contributor", "990001:9902:10"),
			("PW-TEST-ALPHA", cls.viewer_user, 9903, "Other User", "Viewer", "990001:9903:9"),
			("PW-TEST-BETA", cls.outsider_user, 9904, "Developer", "Contributor", "990002:9904:10"),
		]
		for proj, usr, emp_id, prole, lvl, mkey in memberships:
			if not frappe.db.exists("Wiki Project Member", {"mapping_key": mkey}):
				frappe.get_doc({
					"doctype": "Wiki Project Member",
					"project": proj,
					"user": usr,
					"employee_id": emp_id,
					"employee_name": usr,
					"project_role": prole,
					"wiki_access_level": lvl,
					"role_id": 1,
					"mapping_key": mkey,
					"still_involved": 1,
				}).insert(ignore_permissions=True)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for code in ("PW-TEST-ALPHA", "PW-TEST-BETA"):
			for dn in frappe.get_all("Wiki Document", filters={"project": code}, pluck="name"):
				for fn in frappe.get_all("File", filters={"attached_to_doctype": "Wiki Document", "attached_to_name": dn}, pluck="name"):
					frappe.delete_doc("File", fn, force=True, ignore_permissions=True)
				frappe.db.delete("Wiki Document Share", {"document": dn})
				frappe.db.delete("Wiki Document Comment", {"document": dn})
				frappe.db.delete("Wiki Document Suggestion", {"document": dn})
				frappe.db.delete("Wiki Document Version", {"document": dn})
				frappe.db.delete("Wiki Notification", {"document": dn})
			frappe.db.delete("Wiki Notification", {"recipient": ("in", [cls.pm_user, cls.dev_user, cls.viewer_user, cls.outsider_user])})
			frappe.db.delete("Wiki Project Member", {"project": code})
			frappe.db.delete("Wiki Document", {"project": code})
			frappe.db.delete("Wiki Space", {"project": code})
			frappe.db.delete("Wiki Project", {"name": code})
		for usr in (cls.pm_user, cls.dev_user, cls.viewer_user, cls.outsider_user):
			if frappe.db.exists("User", usr):
				frappe.delete_doc("User", usr, force=True, ignore_permissions=True)
		frappe.db.commit()
		super().tearDownClass()

	def tearDown(self):
		frappe.set_user("Administrator")
		if hasattr(frappe.local, "_pw_proj_access_cache"):
			frappe.local._pw_proj_access_cache.clear()
		if hasattr(frappe.local, "request"):
			del frappe.local.request

	def test_project_visibility_and_pm_roster(self):
		frappe.set_user(self.pm_user)
		pm_projs = {p.name: p for p in get_my_projects()}
		self.assertIn("PW-TEST-ALPHA", pm_projs)
		self.assertNotIn("PW-TEST-BETA", pm_projs)
		self.assertTrue(pm_projs["PW-TEST-ALPHA"].is_pm)
		self.assertEqual(pm_projs["PW-TEST-ALPHA"].oic_name, "Test OIC Officer")
		self.assertIn("PM User", pm_projs["PW-TEST-ALPHA"].pm_name)

		details = get_project_details("PW-TEST-ALPHA")
		self.assertEqual(details["oic_name"], "Test OIC Officer")
		self.assertIn("PM User", details["pm_name"])

		members = get_project_members("PW-TEST-ALPHA")
		member_users = {m["user"] for m in members}
		self.assertEqual(member_users, {self.pm_user, self.dev_user, self.viewer_user})

		frappe.set_user(self.outsider_user)
		out_projs = {p.name for p in get_my_projects()}
		self.assertIn("PW-TEST-BETA", out_projs)
		self.assertNotIn("PW-TEST-ALPHA", out_projs)
		with self.assertRaises(frappe.PermissionError):
			get_project_members("PW-TEST-ALPHA")
		with self.assertRaises(frappe.PermissionError):
			get_project_details("PW-TEST-ALPHA")

	def test_spaces_and_per_document_sharing(self):
		frappe.set_user(self.pm_user)
		space = create_space("PW-TEST-ALPHA", "Architecture Specs", "", "System design")
		doc1 = save_document(
			title="API Design",
			content="<h1>API</h1><p>Initial body</p>",
			project="PW-TEST-ALPHA",
			space=space["name"],
		)
		doc2 = save_document(
			title="Runbook",
			content="<p>Runbook v1</p>",
			project="PW-TEST-ALPHA",
			space=space["name"],
		)

		frappe.set_user(self.viewer_user)
		self.assertFalse(any(d["name"] == doc1["name"] for d in get_project_documents("PW-TEST-ALPHA")))
		with self.assertRaises(frappe.PermissionError):
			get_document(doc1["name"])
		with self.assertRaises(frappe.PermissionError):
			save_document(name=doc1["name"], content="<p>Unauthorized</p>")

		frappe.set_user(self.pm_user)
		matrix = get_member_permissions_matrix(doc1["name"])
		self.assertEqual(matrix["restrict_access"], 1)
		self.assertTrue(any(m["user"] == self.viewer_user and m["permission_level"] == "None" for m in matrix["members"]))

		shareable = {u["user"] for u in get_shareable_users(doc1["name"])}
		self.assertIn(self.viewer_user, shareable)
		self.assertNotIn(self.outsider_user, shareable)

		share_document(doc1["name"], self.viewer_user, "Write")
		share_document(doc2["name"], self.viewer_user, "Review")

		with self.assertRaises(frappe.ValidationError):
			share_document(doc1["name"], self.outsider_user, "Read")

		frappe.set_user(self.viewer_user)
		self.assertTrue(any(d["name"] == doc1["name"] for d in get_project_documents("PW-TEST-ALPHA")))
		saved = save_document(name=doc1["name"], content="<h1>API</h1><p>Edited by viewer</p>")
		self.assertEqual(saved["version"], 2)

		with self.assertRaises(frappe.PermissionError):
			save_document(name=doc2["name"], content="<p>Direct edit blocked</p>")

		comment = add_comment(doc2["name"], "Please clarify step 2", quoted_text="Runbook v1")
		self.assertEqual(comment["comment_by"], self.viewer_user)
		self.assertEqual(len(get_comments(doc2["name"])), 1)
		sug = suggest_modification(
			doc2["name"],
			summary="Expand runbook",
			proposed_content="<p>Runbook v1 — expanded with rollback steps</p>",
		)
		self.assertEqual(sug["status"], "Open")

		frappe.set_user(self.pm_user)
		sugs = get_suggestions(doc2["name"])
		self.assertTrue(any(s["name"] == sug["name"] for s in sugs))
		accepted = review_suggestion(sug["name"], "Accepted", "Good catch")
		self.assertEqual(accepted["status"], "Accepted")
		self.assertIn("rollback steps", get_document(doc2["name"])["content"])

		update_share_permission(doc1["name"], self.viewer_user, "Read")
		frappe.set_user(self.viewer_user)
		with self.assertRaises(frappe.PermissionError):
			save_document(name=doc1["name"], content="<p>Downgraded to Read</p>")
		with self.assertRaises(frappe.PermissionError):
			suggest_modification(doc1["name"], summary="Blocked", proposed_content="<p>No</p>")
		# Read users CAN post comments on the document
		read_comment = add_comment(doc1["name"], "Looks good from Read user")
		self.assertEqual(read_comment["comment_by"], self.viewer_user)

		frappe.set_user(self.pm_user)
		revoke_share(doc1["name"], self.viewer_user)
		shares_left = get_document_shares(doc1["name"])
		self.assertEqual(len(shares_left), 0)

		frappe.set_user(self.viewer_user)
		with self.assertRaises(frappe.PermissionError):
			get_document(doc1["name"])

		frappe.set_user(self.pm_user)
		set_document_visibility(doc1["name"], 0)
		pub_matrix = get_member_permissions_matrix(doc1["name"])
		self.assertEqual(pub_matrix["restrict_access"], 0)
		self.assertTrue(all(m["permission_level"] == "Read" for m in pub_matrix["members"]))

		# Both Viewer and Contributor default to Read when All Project Members is selected
		frappe.set_user(self.viewer_user)
		doc1_meta = get_document(doc1["name"])
		self.assertEqual(doc1_meta["effective_permission"], "Read")
		self.assertTrue(doc1_meta["can_comment"])
		pub_comment = add_comment(doc1["name"], "Comment from default Read member")
		self.assertEqual(pub_comment["comment_by"], self.viewer_user)
		frappe.set_user(self.dev_user)
		self.assertEqual(get_document(doc1["name"])["effective_permission"], "Read")
		with self.assertRaises(frappe.PermissionError):
			save_document(name=doc1["name"], content="<p>Blocked until creator grants Write</p>")

		# Creator grants Write to dev_user under All Project Members
		frappe.set_user(self.pm_user)
		share_document(doc1["name"], self.dev_user, "Write")
		frappe.set_user(self.dev_user)
		self.assertEqual(get_document(doc1["name"])["effective_permission"], "Write")
		frappe.set_user(self.pm_user)

		# Clicking Save with no changes compared to last version keeps the same version
		unchanged = save_document(name=doc1["name"], content="<h1>API</h1><p>Edited by viewer</p>", create_version=1)
		self.assertEqual(unchanged["version"], 2)
		self.assertFalse(unchanged["version_created"])
		self.assertEqual(len(get_document_versions(doc1["name"])), 2)

		# Auto-save (create_version=0) updates content without creating a version snapshot or tabVersion row
		before_tv = frappe.db.count("Version", {"ref_doctype": "Wiki Document", "docname": doc1["name"]})
		draft = save_document(name=doc1["name"], content="<h1>API</h1><p>Draft edit</p>", create_version=0)
		self.assertEqual(draft["version"], 2)
		self.assertFalse(draft["version_created"])
		self.assertEqual(len(get_document_versions(doc1["name"])), 2)
		self.assertEqual(frappe.db.count("Version", {"ref_doctype": "Wiki Document", "docname": doc1["name"]}), before_tv)

		# Clicking Save after auto-save changed content vs v2 DOES create v3 even if same as draft
		explicit = save_document(name=doc1["name"], content="<h1>API</h1><p>Draft edit</p>", create_version=1)
		self.assertEqual(explicit["version"], 3)
		self.assertTrue(explicit["version_created"])

		# Clicking Save again with identical content keeps v3
		unchanged_v3 = save_document(name=doc1["name"], content="<h1>API</h1><p>Draft edit</p>", create_version=1)
		self.assertEqual(unchanged_v3["version"], 3)
		self.assertFalse(unchanged_v3["version_created"])

		versions = get_document_versions(doc1["name"])
		self.assertEqual([v["version_number"] for v in versions], [3, 2, 1])
		self.assertNotIn("content", versions[0])  # Metadata only until viewed
		snap = get_document_version_content(doc1["name"], versions[-1]["name"])
		self.assertIn("Initial body", snap["content"])

		restored = restore_document_version(doc1["name"], versions[-1]["name"])
		self.assertIn("Initial body", restored["content"])

		delete_document(doc1["name"])
		delete_document(doc2["name"])

	def test_personal_workspace_isolation_and_sharing(self):
		frappe.set_user(self.dev_user)
		pdoc = save_document(title="Dev Secret Note", content="<p>Private thoughts</p>", is_personal=1)
		my_personal = get_personal_documents()
		self.assertTrue(any(d["name"] == pdoc["name"] for d in my_personal))

		for other in (self.pm_user, self.outsider_user):
			frappe.set_user(other)
			with self.assertRaises(frappe.PermissionError):
				get_document(pdoc["name"])

		frappe.set_user(self.dev_user)
		share_document(pdoc["name"], self.pm_user, "Read")

		frappe.set_user(self.pm_user)
		shared = get_shared_with_me()
		self.assertTrue(any(d["name"] == pdoc["name"] and d["permission_level"] == "Read" for d in shared))
		self.assertEqual(get_document(pdoc["name"])["effective_permission"], "Read")
		with self.assertRaises(frappe.PermissionError):
			save_document(name=pdoc["name"], content="<p>Should fail</p>")

		frappe.set_user(self.dev_user)
		revoke_share(pdoc["name"], self.pm_user)
		frappe.set_user(self.pm_user)
		with self.assertRaises(frappe.PermissionError):
			get_document(pdoc["name"])

		frappe.set_user(self.dev_user)
		delete_document(pdoc["name"])

	def test_security_and_permission_edge_cases(self):
		# 1. Ex-project member loses shared project doc access when still_involved=0
		frappe.set_user(self.pm_user)
		doc = save_document(title="Sec Doc", content="<p>Secret</p>", project="PW-TEST-ALPHA")
		share_document(doc["name"], self.viewer_user, "Write")

		frappe.set_user("Administrator")
		frappe.db.set_value("Wiki Project Member", {"project": "PW-TEST-ALPHA", "user": self.viewer_user}, "still_involved", 0)
		frappe.db.commit()
		if hasattr(frappe.local, "_pw_proj_access_cache"):
			frappe.local._pw_proj_access_cache.clear()

		frappe.set_user(self.viewer_user)
		with self.assertRaises(frappe.PermissionError):
			get_document(doc["name"])
		self.assertFalse(any(d["name"] == doc["name"] for d in get_shared_with_me()))

		# Restore involvement and verify Manager is NOT downgraded by Read share on project-wide doc
		frappe.set_user("Administrator")
		frappe.db.set_value("Wiki Project Member", {"project": "PW-TEST-ALPHA", "user": self.viewer_user}, "still_involved", 1)
		frappe.db.commit()
		if hasattr(frappe.local, "_pw_proj_access_cache"):
			frappe.local._pw_proj_access_cache.clear()

		frappe.set_user(self.pm_user)
		set_document_visibility(doc["name"], 0)
		frappe.set_user(self.dev_user)
		# All project members default to Read under restrict_access=0 until creator grants Write/Review
		self.assertEqual(get_document(doc["name"])["effective_permission"], "Read")
		frappe.set_user(self.pm_user)
		share_document(doc["name"], self.dev_user, "Write")
		frappe.set_user(self.dev_user)
		self.assertEqual(get_document(doc["name"])["effective_permission"], "Write")

		# 2. Cross-project space & base64 data URI rejection & XSS sanitization
		frappe.set_user(self.outsider_user)
		beta_details = get_project_details("PW-TEST-BETA")
		beta_space = beta_details["spaces"][0]["name"]

		frappe.set_user(self.pm_user)
		with self.assertRaises(frappe.ValidationError):
			save_document(title="Bad Space", content="<p>x</p>", project="PW-TEST-ALPHA", space=beta_space)
		with self.assertRaises(frappe.ValidationError):
			save_document(title="Base64", content='<img src="data:image/png;base64,AAAA">', project="PW-TEST-ALPHA")

		# 3. Wiki Project Member ORM get_list is isolated to user's own projects
		frappe.set_user(self.viewer_user)
		rows = frappe.get_list("Wiki Project Member", fields=["project"], limit_page_length=50)
		self.assertTrue(all(r.project == "PW-TEST-ALPHA" for r in rows))

		# 4. upload_image blocks SVG & unauthorized users, allows valid private PNG attached to doc
		svg_builder = EnvironBuilder(
			method="POST",
			data={"file": (io.BytesIO(b"<svg><script>alert(1)</script></svg>"), "evil.svg", "image/svg+xml"), "document": doc["name"]},
		)
		frappe.local.request = Request(svg_builder.get_environ())
		frappe.set_user(self.pm_user)
		with self.assertRaises(frappe.ValidationError):
			upload_image(document=doc["name"])

		png_builder = EnvironBuilder(
			method="POST",
			data={"file": (io.BytesIO(_make_png_bytes()), "ok.png", "image/png"), "document": doc["name"]},
		)
		frappe.local.request = Request(png_builder.get_environ())
		# Viewer has no Write permission on doc (Viewer project role + Read/None share)
		frappe.set_user(self.pm_user)
		revoke_share(doc["name"], self.viewer_user)
		frappe.set_user(self.viewer_user)
		with self.assertRaises(frappe.PermissionError):
			upload_image(document=doc["name"])

		frappe.set_user(self.pm_user)
		up = upload_image(document=doc["name"])
		self.assertTrue(up["file_url"].startswith("/private/files/"))

		# 5. DOCX download builds valid OOXML ZIP with text, tables, and embedded images, and checks permissions
		import xml.etree.ElementTree as ET
		import zipfile

		save_document(
			name=doc["name"],
			content=f'<h2>Export Heading</h2><p>Hello <strong>World</strong></p><table><tr><th>Col</th></tr><tr><td>Val</td></tr></table><img src="{up["file_url"]}">',
		)
		frappe.set_user(self.outsider_user)
		with self.assertRaises(frappe.PermissionError):
			download_docx(doc["name"])

		frappe.set_user(self.viewer_user)
		download_docx(doc["name"])
		self.assertEqual(frappe.local.response.type, "download")
		self.assertTrue(frappe.local.response.filename.endswith(".docx"))
		with zipfile.ZipFile(io.BytesIO(frappe.local.response.filecontent), "r") as zf:
			names = set(zf.namelist())
			self.assertIn("[Content_Types].xml", names)
			self.assertIn("word/document.xml", names)
			self.assertIn("word/styles.xml", names)
			self.assertIn("word/numbering.xml", names)
			self.assertTrue(any(n.startswith("word/media/") for n in names))
			doc_xml = zf.read("word/document.xml").decode("utf-8")
			ET.fromstring(doc_xml)
			self.assertIn("Export Heading", doc_xml)
			self.assertIn("World", doc_xml)

		frappe.set_user(self.pm_user)
		delete_document(doc["name"])
		self.assertFalse(frappe.db.exists("File", {"file_url": up["file_url"]}))

	def test_optimistic_locking_and_batch_queries(self):
		frappe.set_user(self.pm_user)
		doc = save_document(title="Lock Test", content="<p>v1</p>", project="PW-TEST-ALPHA")
		stale_modified = doc["modified"]

		# Advance modified timestamp by saving once
		res2 = save_document(name=doc["name"], content="<p>v2</p>", expected_modified=stale_modified)
		self.assertEqual(res2["version"], 2)

		# Stale save with old expected_modified must fail with TimestampMismatchError
		with self.assertRaises(frappe.TimestampMismatchError):
			save_document(name=doc["name"], content="<p>stale</p>", expected_modified=stale_modified)

		# Force overwrite succeeds
		res3 = save_document(name=doc["name"], content="<p>forced</p>", expected_modified=stale_modified, force=1)
		self.assertEqual(res3["version"], 3)

		# Create multiple docs and verify get_project_documents stays constant-query (no N+1)
		extra_docs = []
		for i in range(12):
			extra_docs.append(save_document(title=f"Batch {i}", content="<p>ok</p>", project="PW-TEST-ALPHA", restrict_access=0)["name"])

		frappe.set_user(self.viewer_user)
		# Warm up DocType metadata cache, then verify query count stays O(1) for 12+ docs
		get_project_documents("PW-TEST-ALPHA")
		orig_sql = frappe.db.sql
		q_count = [0]

		def counting_sql(*args, **kwargs):
			q_count[0] += 1
			return orig_sql(*args, **kwargs)

		frappe.db.sql = counting_sql
		try:
			visible = get_project_documents("PW-TEST-ALPHA")
		finally:
			frappe.db.sql = orig_sql

		self.assertGreaterEqual(len(visible), 12)
		self.assertLessEqual(q_count[0], 6)

		frappe.set_user(self.pm_user)
		for dn in [doc["name"]] + extra_docs:
			delete_document(dn)

	def test_admin_only_desk_access(self):
		from types import SimpleNamespace
		from project_wiki.permissions import enforce_admin_only_desk

		frappe.local.request = SimpleNamespace(path="/app/user")
		frappe.set_user(self.pm_user)
		with self.assertRaises(frappe.PermissionError):
			enforce_admin_only_desk()

		frappe.set_user("Administrator")
		enforce_admin_only_desk()

	def test_mentions_notifications_and_activity_badges(self):
		frappe.set_user(self.pm_user)
		doc = save_document(
			title="Mention & Notice Doc",
			content=f'<p>Please review <span class="pw-mention" data-mention="true" data-user="{self.dev_user}">@Dev User</span></p>',
			project="PW-TEST-ALPHA",
			restrict_access=0,
		)

		# Mentionable users only include project members
		mentionable = {u["user"] for u in get_mentionable_users(doc["name"])}
		self.assertIn(self.dev_user, mentionable)
		self.assertIn(self.viewer_user, mentionable)
		self.assertNotIn(self.outsider_user, mentionable)

		# Dev received exactly 1 Mention notification with project_name populated
		frappe.set_user(self.dev_user)
		dev_notifs = get_my_notifications()
		mention_notifs = [n for n in dev_notifs["notifications"] if n["document"] == doc["name"] and n["notification_type"] == "Mention"]
		self.assertEqual(len(mention_notifs), 1)
		self.assertEqual(mention_notifs[0]["project_name"], "Alpha Wiki Project")
		self.assertGreaterEqual(dev_notifs["unread_count"], 1)

		# Another user cannot mark Dev's notification read
		frappe.set_user(self.viewer_user)
		with self.assertRaises(frappe.PermissionError):
			mark_notification_read(mention_notifs[0]["name"])

		# Restricted doc mention should not notify an unshared user who cannot open the doc
		frappe.set_user(self.pm_user)
		restricted_doc = save_document(
			title="Restricted Mention Doc",
			content=f'<p>Ping <span class="pw-mention" data-mention="true" data-user="{self.viewer_user}">@Viewer</span></p>',
			project="PW-TEST-ALPHA",
			restrict_access=1,
		)
		frappe.set_user(self.viewer_user)
		self.assertFalse(
			any(n["document"] == restricted_doc["name"] for n in get_my_notifications()["notifications"])
		)
		frappe.set_user(self.pm_user)
		delete_document(restricted_doc["name"])

		# Re-saving without adding new mentions does not create duplicate notifications
		frappe.set_user(self.pm_user)
		save_document(
			name=doc["name"],
			content=f'<p>Updated body <span class="pw-mention" data-mention="true" data-user="{self.dev_user}">@Dev User</span></p>',
		)
		frappe.set_user(self.dev_user)
		dev_notifs_after = get_my_notifications()
		self.assertEqual(
			len([n for n in dev_notifs_after["notifications"] if n["document"] == doc["name"] and n["notification_type"] == "Mention"]),
			1,
		)

		# Opening comments marks comment-mentions read WITHOUT clearing unread doc-body mention; doc_mentions clears it
		dev_doc_meta = get_document(doc["name"])
		self.assertTrue(dev_doc_meta["has_unread_doc_mention"])
		mark_doc_activity_seen(doc["name"], "comments")
		self.assertTrue(get_document(doc["name"])["has_unread_doc_mention"])
		mark_doc_activity_seen(doc["name"], "doc_mentions")
		self.assertFalse(get_document(doc["name"])["has_unread_doc_mention"])

		# Viewer posts a comment mentioning Dev -> Dev gets Mention notif, PM (owner) gets Comment notif
		frappe.set_user(self.viewer_user)
		add_comment(doc["name"], "Check this @Dev User", mentioned_users=[self.dev_user])

		# Grant Dev Write and Viewer Review -> Dev gets Comment notif on untagged comment AND Suggestion notif
		frappe.set_user(self.pm_user)
		share_document(doc["name"], self.dev_user, "Write")
		share_document(doc["name"], self.viewer_user, "Review")
		frappe.set_user(self.viewer_user)
		add_comment(doc["name"], "General untagged note for writers")
		sug = suggest_modification(
			doc["name"],
			"Add tests",
			f'<p>Expanded content for <span class="pw-mention" data-mention="true" data-user="{self.viewer_user}">@Viewer User</span></p>',
		)

		frappe.set_user(self.dev_user)
		dev_all = get_my_notifications()["notifications"]
		dev_sug_notifs = [n for n in dev_all if n["document"] == doc["name"] and n["notification_type"] == "Suggestion"]
		dev_comment_notifs = [n for n in dev_all if n["document"] == doc["name"] and n["notification_type"] == "Comment"]
		self.assertEqual(len(dev_sug_notifs), 1)
		self.assertEqual(len(dev_comment_notifs), 1)

		# Activity counts appear in get_document and get_project_documents
		frappe.set_user(self.pm_user)
		meta = get_document(doc["name"])
		self.assertEqual(meta["unresolved_comment_count"], 2)
		self.assertEqual(meta["open_suggestion_count"], 1)
		self.assertEqual(meta["unseen_comment_count"], 2)
		self.assertEqual(meta["unseen_suggestion_count"], 1)

		# Marking comments/suggestions seen clears unseen counts and persists across Redis cache clears
		mark_doc_activity_seen(doc["name"], "comments")
		mark_doc_activity_seen(doc["name"], "suggestions")
		frappe.cache().delete_value(f"pw_doc_seen:{self.pm_user}")
		meta_seen = get_document(doc["name"])
		self.assertEqual(meta_seen["unseen_comment_count"], 0)
		self.assertEqual(meta_seen["unseen_suggestion_count"], 0)
		self.assertEqual(meta_seen["unresolved_comment_count"], 2)

		proj_docs = {d["name"]: d for d in get_project_documents("PW-TEST-ALPHA")}
		self.assertEqual(proj_docs[doc["name"]]["unresolved_comment_count"], 2)
		self.assertEqual(proj_docs[doc["name"]]["open_suggestion_count"], 1)
		self.assertFalse(proj_docs[doc["name"]]["has_unseen_comment"])
		self.assertFalse(proj_docs[doc["name"]]["has_unseen_suggestion"])

		# Viewer posts another comment -> PM sees has_unseen_comment=True in project doc list
		frappe.set_user(self.viewer_user)
		c3 = add_comment(doc["name"], "Follow-up comment")
		frappe.set_user(self.pm_user)
		proj_docs_after = {d["name"]: d for d in get_project_documents("PW-TEST-ALPHA")}
		self.assertTrue(proj_docs_after[doc["name"]]["has_unseen_comment"])

		# Resolving all open comments removes unseen red dot instead of bumping modified into an unseen dot
		for c_row in get_comments(doc["name"]):
			if not c_row["is_resolved"]:
				resolve_comment(c_row["name"])
		proj_docs_resolved = {d["name"]: d for d in get_project_documents("PW-TEST-ALPHA")}
		self.assertFalse(proj_docs_resolved[doc["name"]]["has_unseen_comment"])
		self.assertEqual(get_document(doc["name"])["unseen_comment_count"], 0)

		# PM sees both Comment and Suggestion notifications and can mark read
		frappe.set_user(self.pm_user)
		pm_notifs = get_my_notifications()
		pm_types = {n["notification_type"] for n in pm_notifs["notifications"] if n["document"] == doc["name"]}
		self.assertIn("Comment", pm_types)
		self.assertIn("Suggestion", pm_types)

		# Mark one read, then mark all read
		first_pm = [n for n in pm_notifs["notifications"] if n["document"] == doc["name"]][0]
		mark_notification_read(first_pm["name"])
		mark_all_notifications_read()
		self.assertEqual(get_my_notifications()["unread_count"], 0)

		# PM accepts suggestion -> Viewer gets BOTH Suggestion Review and new Mention from accepted body
		review_suggestion(sug["name"], "Accepted", "Looks great")
		frappe.set_user(self.viewer_user)
		viewer_types = {n["notification_type"] for n in get_my_notifications()["notifications"] if n["document"] == doc["name"]}
		self.assertIn("Suggestion Review", viewer_types)
		self.assertIn("Mention", viewer_types)

		# Rejected suggestion also notifies suggester
		sug2 = suggest_modification(doc["name"], "Minor tweak", "<p>Alt edit</p>")
		frappe.set_user(self.pm_user)
		review_suggestion(sug2["name"], "Rejected", "Keep current text")
		frappe.set_user(self.viewer_user)
		review_titles = [
			n["title"] for n in get_my_notifications()["notifications"]
			if n["document"] == doc["name"] and n["notification_type"] == "Suggestion Review"
		]
		self.assertTrue(any("rejected" in t.lower() for t in review_titles))

		frappe.set_user(self.pm_user)
		delete_document(doc["name"])

	def test_data_leak_and_production_hardening(self):
		import zipfile

		# 1. Cross-document /private/files/ exfiltration & path traversal blocked in .docx export
		frappe.set_user(self.pm_user)
		secret_doc = save_document(title="Confidential Doc", content="<p>Top secret</p>", project="PW-TEST-ALPHA", restrict_access=1)
		png_builder = EnvironBuilder(
			method="POST",
			data={"file": (io.BytesIO(_make_png_bytes()), "secret_diagram.png", "image/png"), "document": secret_doc["name"]},
		)
		frappe.local.request = Request(png_builder.get_environ())
		secret_img = upload_image(document=secret_doc["name"])

		frappe.set_user(self.dev_user)
		# Dev cannot read secret_doc; even if Dev embeds secret_img URL or ../ path into their own doc, docx export strips it
		dev_doc = save_document(
			title="Attacker Doc",
			content=f'<p>Leak test</p><img src="{secret_img["file_url"]}"><img src="/private/files/../../site_config.json">',
			project="PW-TEST-ALPHA",
			restrict_access=1,
		)
		download_docx(dev_doc["name"])
		with zipfile.ZipFile(io.BytesIO(frappe.local.response.filecontent), "r") as zf:
			self.assertFalse(any(n.startswith("word/media/") for n in zf.namelist()))
		delete_document(dev_doc["name"])
		frappe.set_user(self.pm_user)
		delete_document(secret_doc["name"])

		# 2. Notifications hidden once recipient loses document access
		doc = save_document(
			title="Revocable Doc",
			content=f'<p>Ping <span class="pw-mention" data-mention="true" data-user="{self.viewer_user}">@Viewer</span></p>',
			project="PW-TEST-ALPHA",
			restrict_access=0,
		)
		frappe.set_user(self.viewer_user)
		self.assertTrue(any(n["document"] == doc["name"] for n in get_my_notifications()["notifications"]))

		frappe.set_user(self.pm_user)
		set_document_visibility(doc["name"], 1)  # Viewer is no longer shared
		frappe.set_user(self.viewer_user)
		self.assertFalse(any(n["document"] == doc["name"] for n in get_my_notifications()["notifications"]))

		# 3. Write-share user cannot escalate ownership or change restrict_access via ORM/REST save
		frappe.set_user(self.pm_user)
		share_document(doc["name"], self.dev_user, "Write")
		frappe.set_user(self.dev_user)
		tampered = frappe.get_doc("Wiki Document", doc["name"])
		tampered.owner_user = self.dev_user
		with self.assertRaises(frappe.PermissionError):
			tampered.save()

		tampered2 = frappe.get_doc("Wiki Document", doc["name"])
		tampered2.restrict_access = 0
		with self.assertRaises(frappe.PermissionError):
			tampered2.save()

		frappe.set_user(self.pm_user)
		delete_document(doc["name"])

		# 4. Personal doc shareable user enumeration requires explicit query when user has no shared project teammates
		frappe.set_user("Administrator")
		solo_user = _ensure_test_user("pw_test_solo@example.com", "Solo User", ["Knowledge Base Contributor"])
		try:
			frappe.set_user(solo_user)
			solo_doc = save_document(title="Solo Note", content="<p>Private</p>", is_personal=1)
			self.assertEqual(get_shareable_users(solo_doc["name"], query=""), [])
			delete_document(solo_doc["name"])
		finally:
			frappe.set_user("Administrator")
			if frappe.db.exists("User", solo_user):
				frappe.delete_doc("User", solo_user, force=True, ignore_permissions=True)
			frappe.db.commit()

		# 5. XSS payloads stripped cleanly while @mention spans remain intact
		frappe.set_user(self.pm_user)
		xss_doc = save_document(
			title="XSS Check",
			content=f'<p>Hi <span class="pw-mention" data-mention="true" data-user="{self.dev_user}">@Dev</span></p>'
					f'<script>alert(1)</script><img src="x" onerror="alert(2)"><a href="javascript:alert(3)">click</a>',
			project="PW-TEST-ALPHA",
		)
		fetched = get_document(xss_doc["name"])["content"]
		self.assertNotIn("<script", fetched.lower())
		self.assertNotIn("onerror", fetched.lower())
		self.assertNotIn("javascript:", fetched.lower())
		self.assertIn(self.dev_user, fetched)
		delete_document(xss_doc["name"])

	def test_strict_single_editor_lock_and_heartbeat(self):
		frappe.set_user(self.pm_user)
		doc = save_document(title="Strict Lock Doc", content="<p>Initial v1</p>", project="PW-TEST-ALPHA", restrict_access=0)
		share_document(doc["name"], self.dev_user, "Write")
		share_document(doc["name"], self.viewer_user, "Review")

		# 1. PM opens & acquires strict lock
		acq_pm = acquire_document_lock(doc["name"], lock_token="tab-pm-1")
		self.assertTrue(acq_pm["acquired"])
		self.assertTrue(acq_pm["locked"])
		self.assertTrue(acq_pm["locked_by_me"])

		# 2. Second tab for PM sees locked_by_same_user_other_tab=True and cannot acquire
		acq_pm2 = acquire_document_lock(doc["name"], lock_token="tab-pm-2")
		self.assertFalse(acq_pm2["acquired"])
		self.assertTrue(acq_pm2["locked_by_same_user_other_tab"])

		# 3. Dev (Write) opens & cannot acquire lock; sees PM's name in live banner metadata
		frappe.set_user(self.dev_user)
		acq_dev = acquire_document_lock(doc["name"], lock_token="tab-dev-1")
		self.assertFalse(acq_dev["acquired"])
		self.assertTrue(acq_dev["locked"])
		self.assertEqual(acq_dev["locked_by"], self.pm_user)
		self.assertFalse(acq_dev["locked_by_me"])

		# Viewer sees live active-editor status
		frappe.set_user(self.viewer_user)
		st_viewer = get_document_lock_status(doc["name"])
		self.assertTrue(st_viewer["locked"])
		self.assertEqual(st_viewer["locked_by"], self.pm_user)
		sug = suggest_modification(doc["name"], "Reviewer note", "<p>Suggested text</p>")

		# 4. Dev cannot save, restore version, or accept suggestion while PM holds lock
		frappe.set_user(self.dev_user)
		with self.assertRaises(frappe.ValidationError):
			save_document(name=doc["name"], content="<p>Blocked overwrite</p>", lock_token="tab-dev-1")
		versions = get_document_versions(doc["name"])
		with self.assertRaises(frappe.ValidationError):
			restore_document_version(doc["name"], versions[0]["name"], lock_token="tab-dev-1")
		with self.assertRaises(frappe.ValidationError):
			review_suggestion(sug["name"], "Accepted", lock_token="tab-dev-1")

		# Non-holder cannot release PM's lock
		rel_dev = release_document_lock(doc["name"], lock_token="tab-dev-1")
		self.assertFalse(rel_dev["released"])

		# 5. PM heartbeat renews lock & PM save succeeds with lock_token
		frappe.set_user(self.pm_user)
		hb_pm = heartbeat_document_lock(doc["name"], lock_token="tab-pm-1")
		self.assertTrue(hb_pm["acquired"])
		saved_pm = save_document(name=doc["name"], content="<p>PM updated</p>", lock_token="tab-pm-1")
		self.assertEqual(saved_pm["version"], 2)

		# Wrong-tab token for PM is blocked while tab-pm-1 holds lock
		with self.assertRaises(frappe.ValidationError):
			save_document(name=doc["name"], content="<p>Wrong tab</p>", lock_token="tab-pm-2")

		# Toggling visibility and saving with same active lock_token never causes a self-409 conflict
		set_document_visibility(doc["name"], 1)
		saved_same_session = save_document(
			name=doc["name"],
			content="<p>PM updated after visibility toggle</p>",
			expected_modified="1999-01-01 00:00:00",
			lock_token="tab-pm-1",
		)
		self.assertEqual(saved_same_session["version"], 3)
		set_document_visibility(doc["name"], 0)
		share_document(doc["name"], self.dev_user, "Write")

		# 6. PM releases lock -> Dev acquires immediately and edits on top of PM's v2
		rel_pm = release_document_lock(doc["name"], lock_token="tab-pm-1")
		self.assertTrue(rel_pm["released"])

		frappe.set_user(self.dev_user)
		acq_dev2 = acquire_document_lock(doc["name"], lock_token="tab-dev-1")
		self.assertTrue(acq_dev2["acquired"])
		saved_dev = save_document(name=doc["name"], content="<p>PM updated + Dev edit</p>", lock_token="tab-dev-1")
		self.assertEqual(saved_dev["version"], 4)

		# 7. If Dev loses Write permission while holding lock, PM auto-evicts or Dev's heartbeat clears it
		frappe.set_user(self.pm_user)
		share_document(doc["name"], self.dev_user, "Read")
		frappe.set_user(self.dev_user)
		hb_revoked = heartbeat_document_lock(doc["name"], lock_token="tab-dev-1")
		self.assertFalse(hb_revoked["acquired"])
		self.assertFalse(hb_revoked["locked"])

		frappe.set_user(self.pm_user)
		self.assertTrue(acquire_document_lock(doc["name"], lock_token="tab-pm-3")["acquired"])
		release_document_lock(doc["name"], lock_token="tab-pm-3")
		delete_document(doc["name"])

	def test_owner_handover_when_member_leaves_or_pm_changes(self):
		from project_wiki.api.sync.mapping_sync import reconcile_orphaned_project_doc_owners
		from project_wiki.cache import bump_perm_epoch

		# 1. Active team member creates a restricted project doc; PM cannot see it while creator is active
		frappe.set_user(self.dev_user)
		dev_doc = save_document(
			title="Dev Handover Doc",
			content="<p>Developer spec</p>",
			project="PW-TEST-ALPHA",
			restrict_access=1,
		)
		frappe.set_user(self.pm_user)
		with self.assertRaises(frappe.PermissionError):
			get_document(dev_doc["name"])

		# Also create a restricted doc owned by current PM
		pm_doc = save_document(
			title="PM Handover Doc",
			content="<p>PM plan</p>",
			project="PW-TEST-ALPHA",
			restrict_access=1,
		)

		frappe.set_user("Administrator")
		new_pm = _ensure_test_user("pw_test_newpm@example.com", "New PM", ["Desk User", "Knowledge Base Editor"])
		new_pm_mem = None
		try:
			# 2. Dev leaves the project (still_involved=0) -> current PM dynamically inherits Owner permission
			frappe.db.set_value(
				"Wiki Project Member",
				{"project": "PW-TEST-ALPHA", "user": self.dev_user},
				"still_involved",
				0,
			)
			frappe.db.commit()
			bump_perm_epoch()

			frappe.set_user(self.pm_user)
			inherited = get_document(dev_doc["name"])
			self.assertEqual(inherited["effective_permission"], "Owner")
			self.assertTrue(inherited["can_write"])
			self.assertTrue(inherited["can_share"])
			self.assertTrue(inherited["can_delete"])
			self.assertTrue(any(d["name"] == dev_doc["name"] and d["can_share"] for d in get_project_documents("PW-TEST-ALPHA")))

			# 3. Old PM leaves and New PM joins -> New PM dynamically inherits Owner on both docs, and sync transfers DB owner_user
			frappe.set_user("Administrator")
			frappe.db.set_value(
				"Wiki Project Member",
				{"project": "PW-TEST-ALPHA", "user": self.pm_user},
				"still_involved",
				0,
			)
			new_pm_mem = frappe.get_doc({
				"doctype": "Wiki Project Member",
				"project": "PW-TEST-ALPHA",
				"user": new_pm,
				"employee_id": 9909,
				"employee_name": "New PM",
				"project_role": "PM",
				"wiki_access_level": "Manager",
				"role_id": 1,
				"mapping_key": "990001:9909:1",
				"still_involved": 1,
			}).insert(ignore_permissions=True)
			frappe.db.commit()
			bump_perm_epoch()

			# Old PM lost access
			frappe.set_user(self.pm_user)
			with self.assertRaises(frappe.PermissionError):
				get_document(pm_doc["name"])

			# New PM sees & owns both restricted docs even before reconcile runs
			frappe.set_user(new_pm)
			self.assertEqual(get_document(pm_doc["name"])["effective_permission"], "Owner")
			self.assertEqual(get_document(dev_doc["name"])["effective_permission"], "Owner")

			# Sync DB owner_user transfer updates persisted owner_user to New PM
			reassigned = reconcile_orphaned_project_doc_owners(projects=["PW-TEST-ALPHA"])
			self.assertGreaterEqual(reassigned, 2)
			self.assertEqual(get_document(pm_doc["name"])["owner_user"], new_pm)
			self.assertEqual(get_document(dev_doc["name"])["owner_user"], new_pm)

			delete_document(pm_doc["name"])
			delete_document(dev_doc["name"])
		finally:
			frappe.set_user("Administrator")
			for dn in (pm_doc["name"], dev_doc["name"]):
				if frappe.db.exists("Wiki Document", dn):
					delete_document(dn)
			if new_pm_mem and frappe.db.exists("Wiki Project Member", new_pm_mem.name):
				frappe.delete_doc("Wiki Project Member", new_pm_mem.name, force=True, ignore_permissions=True)
			if frappe.db.exists("User", new_pm):
				frappe.delete_doc("User", new_pm, force=True, ignore_permissions=True)
			frappe.db.set_value("Wiki Project Member", {"project": "PW-TEST-ALPHA", "user": self.dev_user}, "still_involved", 1)
			frappe.db.set_value("Wiki Project Member", {"project": "PW-TEST-ALPHA", "user": self.pm_user}, "still_involved", 1)
			frappe.db.commit()
			bump_perm_epoch()

	def test_suggestion_append_overwrite_and_reject(self):
		frappe.set_user(self.pm_user)
		doc = save_document(title="Compare Doc", content="<p>Intro paragraph</p>", project="PW-TEST-ALPHA", restrict_access=0)
		share_document(doc["name"], self.viewer_user, "Review")

		# Viewer drafts suggestion based on v1 adding a new section
		frappe.set_user(self.viewer_user)
		sug_append = suggest_modification(
			doc["name"],
			"Add summary",
			"<p>Intro paragraph</p><p>Reviewer addition</p>",
		)

		# PM updates doc to v2 before reviewing Viewer's v1 suggestion
		frappe.set_user(self.pm_user)
		save_document(name=doc["name"], content="<p>Intro paragraph v2</p><p>PM section</p>")

		# get_suggestions includes base_content for comparison
		s_rows = get_suggestions(doc["name"])
		self.assertIn("Intro paragraph", s_rows[0]["base_content"])

		# 1. Append extracts only new block(s) without duplicating Intro paragraph
		res_app = review_suggestion(sug_append["name"], "Accepted", apply_mode="append")
		self.assertEqual(res_app["apply_mode"], "append")
		self.assertIn("Intro paragraph v2", res_app["content"])
		self.assertIn("PM section", res_app["content"])
		self.assertIn("Reviewer addition", res_app["content"])
		self.assertEqual(res_app["content"].count("Intro paragraph"), 1)

		# 2. Overwrite replaces document content with suggestion
		frappe.set_user(self.viewer_user)
		sug_over = suggest_modification(doc["name"], "Full rewrite", "<p>Clean replacement text</p>", proposed_title="Rewritten Doc")
		frappe.set_user(self.pm_user)
		res_over = review_suggestion(sug_over["name"], "Accepted", apply_mode="overwrite")
		self.assertEqual(res_over["apply_mode"], "overwrite")
		self.assertEqual(res_over["title"], "Rewritten Doc")
		self.assertIn("Clean replacement text", res_over["content"])
		self.assertNotIn("PM section", res_over["content"])

		# 3. Reject leaves content unchanged
		frappe.set_user(self.viewer_user)
		sug_rej = suggest_modification(doc["name"], "Bad edit", "<p>Should not apply</p>")
		frappe.set_user(self.pm_user)
		res_rej = review_suggestion(sug_rej["name"], "Rejected")
		self.assertEqual(res_rej["status"], "Rejected")
		self.assertIn("Clean replacement text", get_document(doc["name"])["content"])

		delete_document(doc["name"])

	def test_redis_caching_blob_trimming_and_security_isolation(self):
		from project_wiki.cache import bump_perm_epoch, get_user_full_names_cached
		from project_wiki.permissions import clear_permission_cache, get_wiki_document_conditions

		frappe.set_user(self.pm_user)
		doc = save_document(
			title="Perf & Security Doc",
			content="<p>Hello <span data-mention='true' data-user='" + self.viewer_user + "'>@Viewer</span></p>",
			project="PW-TEST-ALPHA",
			restrict_access=0,
		)

		# 1. HTML is single source of truth: content_json is cleared/omitted on save & fetch
		self.assertIsNone(frappe.db.get_value("Wiki Document", doc["name"], "content_json"))
		loaded = get_document(doc["name"])
		self.assertNotIn("content_json", loaded)
		self.assertIn("Hello", loaded["content"])

		# 2. Notifications cache hit & instant invalidation on permission revocation
		frappe.set_user(self.viewer_user)
		n1 = get_my_notifications()
		self.assertTrue(any(n["document"] == doc["name"] for n in n1["notifications"]))
		# Second call hits Redis/memory cleanly and matches
		n2 = get_my_notifications()
		self.assertEqual(n1["unread_count"], n2["unread_count"])

		# Revoking visibility must immediately hide doc from viewer notifications (even if cached)
		frappe.set_user(self.pm_user)
		set_document_visibility(doc["name"], 1)
		frappe.set_user(self.viewer_user)
		n3 = get_my_notifications()
		self.assertFalse(any(n["document"] == doc["name"] for n in n3["notifications"]))

		# 3. Lock status / comment / version reads never need content blob and respect permissions
		with self.assertRaises(frappe.PermissionError):
			get_document_lock_status(doc["name"])
		with self.assertRaises(frappe.PermissionError):
			get_comments(doc["name"])
		with self.assertRaises(frappe.PermissionError):
			get_suggestions(doc["name"])
		with self.assertRaises(frappe.PermissionError):
			get_document_versions(doc["name"])

		# 4. Guest user blocked on every protected endpoint & SQL conditions fail closed
		frappe.set_user("Guest")
		self.assertEqual(get_wiki_document_conditions("Guest"), "1=0")
		with self.assertRaises(frappe.AuthenticationError):
			get_document(doc["name"])
		with self.assertRaises(frappe.AuthenticationError):
			get_my_notifications()
		with self.assertRaises(frappe.AuthenticationError):
			save_document(title="Hack", content="<p>x</p>", is_personal=1)

		# 5. Outsider cannot query doc/versions/comments via frappe.client REST API
		frappe.set_user(self.outsider_user)
		from frappe import client as frappe_client
		listed = frappe_client.get_list("Wiki Document", filters={"name": doc["name"]}, fields=["name"])
		self.assertEqual(listed, [])

		# 6. User full_name batch helper + project access cache invalidation work cleanly
		frappe.set_user(self.pm_user)
		clear_permission_cache()
		names = get_user_full_names_cached([self.pm_user, self.dev_user])
		self.assertIn(self.pm_user, names)
		self.assertIn(self.dev_user, names)
		bump_perm_epoch()

		delete_document(doc["name"])

	def test_promot_sso_login_multi_format_and_security(self):
		import base64
		from datetime import datetime, timedelta, timezone
		import uuid
		from cryptography.hazmat.primitives import serialization
		from cryptography.hazmat.primitives.asymmetric import rsa
		import jwt

		from project_wiki.api.auth import (
			generate_test_parent_token,
			generate_test_sso_token,
			sso_callback,
			sso_login,
		)

		frappe.set_user("Administrator")
		settings = frappe.get_single("Wiki SSO Settings")
		orig_settings = {
			"enabled": settings.enabled,
			"sso_provider": settings.sso_provider,
			"issuer": settings.issuer,
			"audience": settings.audience,
			"algorithm": settings.algorithm,
			"public_key": settings.public_key,
			"token_expiry": settings.token_expiry,
			"auto_create_users": settings.auto_create_users,
		}
		orig_aes = frappe.conf.get("parent_token_aes_key")
		orig_hmac = frappe.conf.get("sso_jwt_secret")
		orig_allow_tests = frappe.conf.get("allow_tests")
		orig_dev_mode = frappe.conf.get("developer_mode")

		priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		priv_pem = priv_key.private_bytes(
			serialization.Encoding.PEM,
			serialization.PrivateFormat.PKCS8,
			serialization.NoEncryption(),
		).decode("utf-8")
		pub_pem = priv_key.public_key().public_bytes(
			serialization.Encoding.PEM,
			serialization.PublicFormat.SubjectPublicKeyInfo,
		).decode("utf-8")

		test_aes_key = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("utf-8")
		test_hmac_secret = "pw-test-hs256-super-secret-key-32bytes!"
		created_users = []
		created_jtis = []

		try:
			settings.enabled = 1
			settings.sso_provider = "ProMot"
			settings.issuer = "ProMot"
			settings.audience = "Promot Wiki"
			settings.algorithm = "RS256"
			settings.public_key = pub_pem
			settings.token_expiry = 60
			settings.auto_create_users = 1
			settings.save(ignore_permissions=True)
			frappe.db.commit()

			frappe.conf.parent_token_aes_key = test_aes_key
			frappe.conf.sso_jwt_secret = test_hmac_secret

			# 1. RS256 JWT SSO login -> auto-provisions Website User with Knowledge Base Editor for Project Manager role & redirects to /project-wiki
			now = datetime.now(timezone.utc)
			jti_rsa = str(uuid.uuid4())
			created_jtis.append(jti_rsa)
			rsa_email = "pw_sso_pm@example.com"
			created_users.append(rsa_email)
			rsa_token = jwt.encode(
				{
					"uid": "SSO-9001",
					"email": rsa_email,
					"name": "SSO Project Manager",
					"roles": ["Project Manager"],
					"jti": jti_rsa,
					"iat": int(now.timestamp()),
					"exp": int((now + timedelta(seconds=60)).timestamp()),
					"iss": "ProMot",
					"aud": "Promot Wiki",
				},
				priv_pem,
				algorithm="RS256",
			)
			frappe.set_user("Guest")
			res_rsa = sso_login(token=rsa_token)
			self.assertEqual(res_rsa["user"], rsa_email)
			self.assertEqual(frappe.local.response.get("location"), "/project-wiki")
			self.assertEqual(frappe.session.user, rsa_email)
			self.assertIn("Knowledge Base Editor", frappe.get_roles(rsa_email))
			self.assertNotIn("System Manager", frappe.get_roles(rsa_email))
			from types import SimpleNamespace
			from project_wiki.permissions import enforce_admin_only_desk
			frappe.local.request = SimpleNamespace(path="/app")
			try:
				with self.assertRaises(frappe.PermissionError):
					enforce_admin_only_desk()
			finally:
				del frappe.local.request

			# Replay of exact same jti must fail
			frappe.set_user("Guest")
			sso_login(token=rsa_token)
			self.assertEqual(frappe.local.response.get("http_status_code"), 401)

			# 2. AES-GCM parent token via generate_test_parent_token -> logs in existing user and redirects to /project-wiki
			frappe.set_user("Administrator")
			aes_gen = generate_test_parent_token(email=self.dev_user, roles=["Developer"])
			created_jtis.append(aes_gen["payload"]["jti"])
			frappe.set_user("Guest")
			res_aes = sso_callback(token=aes_gen["token"])
			self.assertEqual(res_aes["user"], self.dev_user)
			self.assertEqual(frappe.local.response.get("location"), "/project-wiki")
			self.assertEqual(frappe.session.user, self.dev_user)

			# 3. HS256 JWT token via generate_test_sso_token also works cleanly
			frappe.set_user("Administrator")
			hs_gen = generate_test_sso_token(email=self.viewer_user, roles=["Viewer"], algorithm="HS256")
			created_jtis.append(hs_gen["payload"]["jti"])
			frappe.set_user("Guest")
			res_hs = sso_login(token=hs_gen["token"])
			self.assertEqual(res_hs["user"], self.viewer_user)
			self.assertEqual(frappe.local.response.get("location"), "/project-wiki")

			# 4. Expired AES token, wrong issuer, and Administrator impersonation must all be rejected
			frappe.set_user("Administrator")
			expired_gen = generate_test_parent_token(email=self.dev_user, expiry_seconds=60)
			# Force expired exp manually
			from project_wiki.api.auth import _encrypt_aes_gcm_token
			bad_claims = dict(expired_gen["payload"])
			bad_claims["exp"] = int((now - timedelta(seconds=120)).timestamp())
			frappe.set_user("Guest")
			sso_login(token=_encrypt_aes_gcm_token(bad_claims, test_aes_key))
			self.assertEqual(frappe.local.response.get("http_status_code"), 401)

			wrong_iss = dict(expired_gen["payload"])
			wrong_iss["iss"] = "UntrustedPortal"
			sso_login(token=_encrypt_aes_gcm_token(wrong_iss, test_aes_key))
			self.assertEqual(frappe.local.response.get("http_status_code"), 401)

			admin_attempt = dict(expired_gen["payload"])
			admin_attempt["email"] = "Administrator"
			admin_attempt["uid"] = "Administrator"
			admin_attempt["jti"] = str(uuid.uuid4())
			sso_login(token=jwt.encode(admin_attempt, priv_pem, algorithm="RS256"))
			self.assertIn(frappe.local.response.get("http_status_code"), (401, 403))

			# Plain unencrypted base64 JSON must NEVER be accepted
			plain_b64 = base64.b64encode(frappe.as_json(expired_gen["payload"]).encode("utf-8")).decode("utf-8")
			sso_login(token=plain_b64)
			self.assertEqual(frappe.local.response.get("http_status_code"), 401)

			# 5. Test token generators reject Guests when allow_tests & developer_mode are off
			orig_in_test = getattr(frappe.flags, "in_test", False)
			frappe.flags.in_test = False
			frappe.conf.allow_tests = 0
			frappe.conf.developer_mode = 0
			frappe.set_user("Guest")
			try:
				with self.assertRaises(frappe.PermissionError):
					generate_test_parent_token(email=self.dev_user)
				with self.assertRaises(frappe.PermissionError):
					generate_test_sso_token(email=self.dev_user)
			finally:
				frappe.flags.in_test = orig_in_test
		finally:
			frappe.set_user("Administrator")
			for jti in created_jtis:
				name = frappe.db.get_value("Wiki SSO Token Log", {"jti": jti}, "name")
				if name:
					frappe.delete_doc("Wiki SSO Token Log", name, force=True, ignore_permissions=True)
			for u in created_users:
				if frappe.db.exists("User", u):
					frappe.delete_doc("User", u, force=True, ignore_permissions=True)
			for k, v in orig_settings.items():
				settings.set(k, v)
			settings.save(ignore_permissions=True)
			if orig_aes is None:
				frappe.conf.pop("parent_token_aes_key", None)
			else:
				frappe.conf.parent_token_aes_key = orig_aes
			if orig_hmac is None:
				frappe.conf.pop("sso_jwt_secret", None)
			else:
				frappe.conf.sso_jwt_secret = orig_hmac
			frappe.conf.allow_tests = orig_allow_tests
			frappe.conf.developer_mode = orig_dev_mode
			frappe.db.commit()

	def test_rate_limiting_and_error_log_file(self):
		import os
		from project_wiki.api.auth import login
		from project_wiki.security import (
			enforce_rate_limit,
			get_error_log_path,
			log_client_error,
			log_wiki_error,
		)

		log_path = get_error_log_path()
		frappe.set_user(self.pm_user)
		log_wiki_error(
			source="tests.audit",
			description="Simulated test diagnostic error",
			context={"document": "DOC-TEST", "token": "super-secret-token", "password": "secret"},
			level="WARNING",
			include_traceback=False,
		)
		self.assertTrue(os.path.isfile(log_path))
		content = open(log_path, encoding="utf-8").read()
		self.assertIn("Source: tests.audit", content)
		self.assertIn("Simulated test diagnostic error", content)
		self.assertNotIn("super-secret-token", content)
		self.assertIn("***REDACTED***", content)

		# Rate limiting triggers TooManyRequestsError (429) cleanly & logs warning
		frappe.flags.pw_test_rate_limit = True
		try:
			scope = f"test_rl_{frappe.generate_hash(length=8)}"
			enforce_rate_limit(scope, limit=2, window_sec=30, key_type="user")
			enforce_rate_limit(scope, limit=2, window_sec=30, key_type="user")
			with self.assertRaises(frappe.TooManyRequestsError):
				enforce_rate_limit(scope, limit=2, window_sec=30, key_type="user")
			self.assertEqual(frappe.local.response.get("http_status_code"), 429)

			# Client error reporting logs sanitized entry
			res = log_client_error(source="document", description="Test UI glitch", context='{"doc":"D1"}')
			self.assertTrue(res["logged"])

			# Wrong password brute-force hits 429 on 6th bad try for that account
			frappe.set_user("Guest")
			rl_email = f"nonexistent_rl_{frappe.generate_hash(length=6)}@example.com"
			for _i in range(5):
				res_bad = login(rl_email, "wrongpw")
				self.assertFalse(res_bad["success"])
			with self.assertRaises(frappe.TooManyRequestsError):
				login(rl_email, "wrongpw")

			# Valid coworker logins/SSO from same shared NAT IP must NOT hit rate limit
			from project_wiki.security import check_rate_limit_blocked, clear_rate_limit
			clear_rate_limit("login_ip_fail", key_type="ip")
			clear_rate_limit("sso_fail_ip", key_type="ip")
			for _i in range(25):
				check_rate_limit_blocked("sso_fail_ip", limit=15, window_sec=60, key_type="ip")
				check_rate_limit_blocked("login_ip_fail", limit=20, window_sec=60, key_type="ip")
		finally:
			frappe.flags.pw_test_rate_limit = False
