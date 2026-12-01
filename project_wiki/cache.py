import json
import redis
import frappe


PERM_EPOCH_KEY = "pw_perm_epoch"
USER_NAME_TTL_SEC = 300
NOTIF_CACHE_TTL_SEC = 60
PROJ_ACCESS_TTL_SEC = 120


def safe_redis(fn, default=None):
	"""Execute a Redis operation without crashing requests if redis_cache restarts or disconnects."""
	try:
		return fn(frappe.cache())
	except (redis.exceptions.RedisError, OSError):
		return default


def get_perm_epoch():
	"""Return monotonic permission epoch stored in Redis (used to invalidate member/notif caches safely)."""
	local_epoch = getattr(frappe.local, "_pw_perm_epoch", None)
	if local_epoch is not None:
		return local_epoch

	def _read(cache):
		val = cache.get(cache.make_key(PERM_EPOCH_KEY))
		if val is None:
			return "0"
		return val.decode("utf-8") if isinstance(val, bytes) else str(val)

	epoch = safe_redis(_read, default="0") or "0"
	frappe.local._pw_perm_epoch = epoch
	return epoch


def bump_perm_epoch():
	"""Atomically increment permission epoch in Redis and clear per-request caches."""
	from project_wiki.permissions import clear_permission_cache

	clear_permission_cache()
	frappe.local._pw_perm_epoch = None

	def _incr(cache):
		new_val = cache.incr(cache.make_key(PERM_EPOCH_KEY))
		return str(new_val)

	new_epoch = safe_redis(_incr, default=None)
	if new_epoch is not None:
		frappe.local._pw_perm_epoch = new_epoch
	return new_epoch


def _notif_cache_key(user):
	return f"pw_notif_cache:{user}"


def get_cached_notifications(user, limit_val, unread_only):
	"""Return cached notifications payload from Redis if epoch matches, else None."""
	if not user or user == "Guest":
		return None
	epoch = get_perm_epoch()
	field = f"{epoch}:{limit_val}:{1 if unread_only else 0}"

	def _read(cache):
		raw = cache.hget(_notif_cache_key(user), field)
		return raw if isinstance(raw, dict) else None

	return safe_redis(_read, default=None)


def set_cached_notifications(user, limit_val, unread_only, payload):
	"""Cache notifications payload in Redis with a short TTL and epoch-tagged hash field."""
	if not user or user == "Guest":
		return
	epoch = get_perm_epoch()
	field = f"{epoch}:{limit_val}:{1 if unread_only else 0}"

	def _write(cache):
		hkey = _notif_cache_key(user)
		cache.hset(hkey, field, payload)
		cache.expire(cache.make_key(hkey), NOTIF_CACHE_TTL_SEC)

	safe_redis(_write)


def invalidate_notification_cache(users=None):
	"""Clear cached notifications in Redis for specific users (or bump perm epoch if global)."""
	if not users:
		bump_perm_epoch()
		return
	keys = [_notif_cache_key(u) for u in set(users) if u]
	if not keys:
		return

	def _del(cache):
		cache.delete_value(keys)

	safe_redis(_del)


def get_user_full_names_cached(user_ids):
	"""Batch-fetch User.full_name via Redis mget, falling back to MariaDB only for cache misses."""
	clean_ids = [u for u in set(user_ids or ()) if u]
	if not clean_ids:
		return {}

	local_map = getattr(frappe.local, "_pw_user_name_cache", None)
	if local_map is None:
		local_map = {}
		frappe.local._pw_user_name_cache = local_map

	result = {}
	missing = []
	for uid in clean_ids:
		if uid in local_map:
			result[uid] = local_map[uid]
		else:
			missing.append(uid)

	if not missing:
		return result

	def _mget(cache):
		raw_keys = [cache.make_key(f"pw_user_fullname:{uid}") for uid in missing]
		return cache.mget(raw_keys)

	cached_vals = safe_redis(_mget, default=None)
	still_missing = []
	if isinstance(cached_vals, list) and len(cached_vals) == len(missing):
		for uid, raw in zip(missing, cached_vals):
			if raw is not None:
				name_val = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
				result[uid] = name_val
				local_map[uid] = name_val
			else:
				still_missing.append(uid)
	else:
		still_missing = list(missing)

	if still_missing:
		rows = frappe.get_all(
			"User",
			filters={"name": ("in", still_missing)},
			fields=["name", "full_name"],
			limit_page_length=0,
		)
		fetched = {r.name: (r.full_name or r.name) for r in rows}
		for uid in still_missing:
			val = fetched.get(uid, uid)
			result[uid] = val
			local_map[uid] = val

		def _mset(cache):
			pipe = cache.pipeline(transaction=False)
			for uid in still_missing:
				pipe.setex(cache.make_key(f"pw_user_fullname:{uid}"), USER_NAME_TTL_SEC, fetched.get(uid, uid))
			pipe.execute()

		safe_redis(_mset)

	return result


def invalidate_user_name_cache(doc=None, method=None):
	"""Invalidate cached User.full_name when a User doc is updated."""
	uid = getattr(doc, "name", None) if doc else None
	if not uid:
		return
	local_map = getattr(frappe.local, "_pw_user_name_cache", None)
	if isinstance(local_map, dict):
		local_map.pop(uid, None)
	safe_redis(lambda cache: cache.delete(cache.make_key(f"pw_user_fullname:{uid}")))


def on_project_member_change(doc=None, method=None):
	"""Invalidate permission caches when Wiki Project Member changes via Desk or sync."""
	bump_perm_epoch()
