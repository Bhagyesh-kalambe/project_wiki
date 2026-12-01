import frappe
from frappe import _
from frappe.utils import now_datetime

from project_wiki.api.sync.user_sync import sync_users
from project_wiki.api.sync.project_sync import sync_projects
from project_wiki.api.sync.mapping_sync import sync_mappings
from project_wiki.security import enforce_rate_limit, log_wiki_error

SYNC_LOCK_KEY = "pw_promot_sync_running"
SYNC_STATUS_KEY = "pw_promot_sync_status"
SYNC_LOCK_TIMEOUT = 3600


def _acquire_sync_lock():
	"""Atomically acquire sync lock in Redis (SET NX EX) to avoid check-then-set races."""
	cache = frappe.cache()
	full_key = cache.make_key(SYNC_LOCK_KEY)
	return bool(cache.set(full_key, "1", nx=True, ex=SYNC_LOCK_TIMEOUT))


def _release_sync_lock():
	cache = frappe.cache()
	cache.delete(cache.make_key(SYNC_LOCK_KEY))


def sync_all(dry_run=True, user_limit=None, project_limit=None, mapping_limit=None):
	"""Synchronize Users -> Projects -> Project-User Mappings in order."""
	if not _acquire_sync_lock():
		return {
			"status": "SKIPPED",
			"reason": "Another sync is already running.",
		}

	cache = frappe.cache()
	cache.set_value(SYNC_STATUS_KEY, {"status": "RUNNING", "started_at": str(now_datetime()), "dry_run": dry_run})
	result = {"dry_run": dry_run, "status": "SUCCESS", "users": None, "projects": None, "mappings": None}

	try:
		users_res = sync_users(dry_run=dry_run, limit=user_limit)
		result["users"] = users_res
		if users_res.get("failed") and users_res["created"] == 0 and users_res["updated"] == 0:
			result["status"] = "FAILED"
			return result

		projects_res = sync_projects(dry_run=dry_run, limit=project_limit)
		result["projects"] = projects_res
		if projects_res.get("failed") and projects_res["created"] == 0 and projects_res["updated"] == 0:
			result["status"] = "FAILED"
			return result

		mappings_res = sync_mappings(dry_run=dry_run, limit=mapping_limit)
		result["mappings"] = mappings_res
		return result
	except Exception as exc:
		frappe.log_error(frappe.get_traceback(), "Project Wiki PROMOT Sync Failed")
		log_wiki_error(
			source="sync.promot_sync.sync_all",
			description="PROMOT synchronization failed during sync pipeline",
			exc=exc,
			context={"dry_run": dry_run},
			level="ERROR",
			include_traceback=True,
		)
		result["status"] = "FAILED"
		result["error"] = _("Sync failed. Please check Error Log for details.")
		return result
	finally:
		result["finished_at"] = str(now_datetime())
		cache.set_value(SYNC_STATUS_KEY, result, expires_in_sec=86400)
		_release_sync_lock()


def run_scheduled_sync():
	"""Hourly scheduler job."""
	from project_wiki.api.notifications import prune_old_read_notifications

	try:
		prune_old_read_notifications(days=90)
	except Exception as exc:
		frappe.log_error(frappe.get_traceback(), "Project Wiki Notification Prune Failed")
		log_wiki_error(
			source="sync.promot_sync.run_scheduled_sync",
			description="Scheduled cleanup of old read notifications failed",
			exc=exc,
			level="ERROR",
			include_traceback=True,
		)

	if frappe.conf.get("promot_api_key"):
		sync_all(dry_run=False)


@frappe.whitelist()
def trigger_sync(dry_run=0):
	"""Queue PROMOT sync on the long background worker so web requests never block or time out."""
	if "System Manager" not in frappe.get_roles(frappe.session.user):
		frappe.throw(_("Only System Manager can trigger PROMOT sync."), frappe.PermissionError)
	enforce_rate_limit("trigger_sync", limit=5, window_sec=300, key_type="user")

	cache = frappe.cache()
	if cache.get(cache.make_key(SYNC_LOCK_KEY)):
		return {"status": "RUNNING", "message": _("PROMOT sync is already running in the background.")}

	is_dry = bool(int(dry_run or 0))
	if getattr(frappe.flags, "in_test", False):
		return sync_all(dry_run=is_dry)

	frappe.enqueue(
		"project_wiki.api.sync.promot_sync.sync_all",
		queue="long",
		timeout=3600,
		dry_run=is_dry,
	)
	return {"status": "QUEUED", "message": _("PROMOT sync started in the background.")}


@frappe.whitelist()
def get_sync_status():
	"""Return current or last PROMOT sync status for System Managers."""
	if "System Manager" not in frappe.get_roles(frappe.session.user):
		frappe.throw(_("Only System Manager can view sync status."), frappe.PermissionError)
	cache = frappe.cache()
	return cache.get_value(SYNC_STATUS_KEY) or {"status": "IDLE"}
