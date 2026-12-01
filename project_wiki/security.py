from collections import OrderedDict
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import threading
import time
import traceback

import frappe
from frappe import _

from project_wiki.cache import safe_redis

LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MB per file
LOG_BACKUP_COUNT = 5
MAX_LOCAL_RL_KEYS = 5000

_SENSITIVE_KEY_TOKENS = ("password", "pwd", "token", "secret", "api_key", "private_key", "authorization", "cookie")
_LOGGER_LOCK = threading.Lock()
_LOCAL_RL_LOCK = threading.Lock()
_LOCAL_RL_BUCKETS = OrderedDict()  # key -> (count, expires_at)
_WIKI_LOGGER = None


def get_error_log_path():
	"""Return absolute path to <bench>/logs/project_wiki_errors.log."""
	try:
		bench_path = frappe.utils.get_bench_path()
	except Exception:
		bench_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
	logs_dir = os.path.join(bench_path, "logs")
	os.makedirs(logs_dir, exist_ok=True)
	return os.path.join(logs_dir, "project_wiki_errors.log")


def _get_wiki_logger():
	global _WIKI_LOGGER
	if _WIKI_LOGGER is not None:
		return _WIKI_LOGGER
	with _LOGGER_LOCK:
		if _WIKI_LOGGER is not None:
			return _WIKI_LOGGER
		logger = logging.getLogger("project_wiki.errors")
		logger.setLevel(logging.INFO)
		logger.propagate = False
		if not logger.handlers:
			handler = RotatingFileHandler(
				get_error_log_path(),
				maxBytes=LOG_MAX_BYTES,
				backupCount=LOG_BACKUP_COUNT,
				encoding="utf-8",
			)
			formatter = logging.Formatter(
				"[%(asctime)s] [%(levelname)s] %(message)s",
				datefmt="%Y-%m-%d %H:%M:%S",
			)
			handler.setFormatter(formatter)
			logger.addHandler(handler)
		_WIKI_LOGGER = logger
		return logger


def _sanitize_context(ctx):
	if not isinstance(ctx, dict):
		return {}
	clean = {}
	for k, v in ctx.items():
		k_low = str(k).lower()
		if any(tok in k_low for tok in _SENSITIVE_KEY_TOKENS):
			clean[k] = "***REDACTED***"
		elif isinstance(v, dict):
			clean[k] = _sanitize_context(v)
		else:
			txt = str(v) if v is not None else ""
			clean[k] = txt[:400]
	return clean


def log_wiki_error(source, description, exc=None, context=None, level="ERROR", include_traceback=True):
	"""
	Write a structured, sanitized diagnostic entry into logs/project_wiki_errors.log
	so developers can inspect where an error came from without exposing internals to users.
	"""
	try:
		user = getattr(getattr(frappe, "session", None), "user", None) or "unknown"
		ip = getattr(frappe.local, "request_ip", None) or "-"
		req = getattr(frappe.local, "request", None)
		req_path = getattr(req, "path", None) or "-"

		ctx = _sanitize_context(context or {})
		exc_part = ""
		tb_part = ""
		if exc is not None:
			exc_part = f" | Exception: {type(exc).__name__}: {str(exc)[:400]}"
		if include_traceback and str(level).upper() == "ERROR":
			tb = traceback.format_exc()
			if tb and "NoneType: None" not in tb:
				tb_part = f"\nTraceback:\n{tb.rstrip()}"
			else:
				frappe_tb = frappe.get_traceback()
				if frappe_tb and "NoneType: None" not in frappe_tb:
					tb_part = f"\nTraceback:\n{frappe_tb.rstrip()}"

		ctx_json = json.dumps(ctx, ensure_ascii=False, default=str) if ctx else "{}"
		msg = (
			f"Source: {source} | User: {user} | IP: {ip} | Path: {req_path} | "
			f"Description: {description} | Context: {ctx_json}{exc_part}{tb_part}"
		)
		logger = _get_wiki_logger()
		lvl = str(level or "ERROR").upper()
		if lvl == "WARNING":
			logger.warning(msg)
		elif lvl == "INFO":
			logger.info(msg)
		else:
			logger.error(msg)
	except Exception:
		# Logging must never break application flow
		pass


def _local_rate_limit_incr(key, window_sec):
	now = time.monotonic()
	with _LOCAL_RL_LOCK:
		entry = _LOCAL_RL_BUCKETS.get(key)
		if entry is None or entry[1] <= now:
			count = 1
			expires_at = now + window_sec
		else:
			count = entry[0] + 1
			expires_at = entry[1]
		_LOCAL_RL_BUCKETS[key] = (count, expires_at)
		_LOCAL_RL_BUCKETS.move_to_end(key)
		while len(_LOCAL_RL_BUCKETS) > MAX_LOCAL_RL_KEYS:
			_LOCAL_RL_BUCKETS.popitem(last=False)
		return count


def _resolve_rl_identity(key_type="user"):
	if key_type == "ip":
		return getattr(frappe.local, "request_ip", None) or "unknown_ip"
	if key_type == "user_or_ip":
		user = getattr(getattr(frappe, "session", None), "user", None)
		if user and user != "Guest":
			return f"u:{user}"
		return f"ip:{getattr(frappe.local, 'request_ip', None) or 'unknown_ip'}"
	user = getattr(getattr(frappe, "session", None), "user", None) or "Guest"
	return f"u:{user}"


def _build_rl_key(scope, key_type="user_or_ip", extra_key=None):
	ident = _resolve_rl_identity(key_type=key_type)
	if extra_key:
		ident = f"{ident}:{extra_key}"
	return ident, f"pw_rl:{scope}:{ident}"


def _read_rl_count(redis_suffix):
	def _get_redis(cache):
		raw = cache.get(cache.make_key(redis_suffix))
		return int(raw) if raw is not None else 0

	val = safe_redis(_get_redis, default=None)
	if val is not None:
		return val

	now = time.monotonic()
	with _LOCAL_RL_LOCK:
		entry = _LOCAL_RL_BUCKETS.get(redis_suffix)
		if entry is None or entry[1] <= now:
			return 0
		return int(entry[0])


def _incr_rl_count(redis_suffix, window_sec):
	def _incr_redis(cache):
		full_key = cache.make_key(redis_suffix)
		pipe = cache.pipeline(transaction=True)
		pipe.incr(full_key)
		pipe.ttl(full_key)
		count, ttl = pipe.execute()
		if int(count) == 1 or int(ttl or -1) < 0:
			cache.expire(full_key, int(window_sec))
		return int(count)

	count = safe_redis(_incr_redis, default=None)
	if count is None:
		count = _local_rate_limit_incr(redis_suffix, int(window_sec))
	return int(count)


def _throw_rate_limited(scope, ident, count, limit, window_sec, message=None):
	log_wiki_error(
		source=f"rate_limit.{scope}",
		description=f"Rate limit exceeded ({count}/{limit} in {window_sec}s)",
		context={"scope": scope, "identifier": ident, "limit": limit, "window_sec": window_sec},
		level="WARNING",
		include_traceback=False,
	)
	frappe.local.response.http_status_code = 429
	err_msg = message or _("Too many requests. Please wait a moment and try again.")
	frappe.throw(err_msg, frappe.TooManyRequestsError)


def check_rate_limit_blocked(scope, limit=10, window_sec=60, key_type="ip", extra_key=None, message=None):
	"""Check failure-based rate limit WITHOUT incrementing (so valid requests from shared NAT IPs never get blocked)."""
	if getattr(frappe.flags, "in_test", False) and not getattr(frappe.flags, "pw_test_rate_limit", False):
		return
	ident, redis_suffix = _build_rl_key(scope, key_type=key_type, extra_key=extra_key)
	count = _read_rl_count(redis_suffix)
	if count >= int(limit):
		_throw_rate_limited(scope, ident, count, limit, window_sec, message=message)


def record_rate_limit_failure(scope, limit=10, window_sec=60, key_type="ip", extra_key=None):
	"""Record an authentication/validation failure toward a rate-limit bucket."""
	if getattr(frappe.flags, "in_test", False) and not getattr(frappe.flags, "pw_test_rate_limit", False):
		return 0
	_ident, redis_suffix = _build_rl_key(scope, key_type=key_type, extra_key=extra_key)
	return _incr_rl_count(redis_suffix, int(window_sec))


def clear_rate_limit(scope, key_type="ip", extra_key=None):
	"""Reset a failure bucket on successful login."""
	_ident, redis_suffix = _build_rl_key(scope, key_type=key_type, extra_key=extra_key)
	safe_redis(lambda cache: cache.delete(cache.make_key(redis_suffix)))
	with _LOCAL_RL_LOCK:
		_LOCAL_RL_BUCKETS.pop(redis_suffix, None)


def enforce_rate_limit(scope, limit=30, window_sec=60, key_type="user_or_ip", extra_key=None, message=None):
	"""
	Enforce a Redis-backed fixed-window rate limit (with bounded in-memory fallback if Redis is offline).
	Raises HTTP 429 TooManyRequestsError and writes a WARNING to project_wiki_errors.log when exceeded.
	"""
	if getattr(frappe.flags, "in_test", False) and not getattr(frappe.flags, "pw_test_rate_limit", False):
		return

	ident, redis_suffix = _build_rl_key(scope, key_type=key_type, extra_key=extra_key)
	count = _incr_rl_count(redis_suffix, int(window_sec))
	if count > int(limit):
		_throw_rate_limited(scope, ident, count, limit, window_sec, message=message)


def enforce_standard_login_ip_guard():
	"""before_request guard for /api/method/login: block IPs with excessive failed password attempts."""
	req = getattr(frappe.local, "request", None)
	if not req:
		return
	path = (req.path or "").strip()
	if path != "/api/method/login" and (getattr(frappe.local, "form_dict", None) or {}).get("cmd") != "login":
		return
	check_rate_limit_blocked(
		"login_ip_fail",
		limit=20,
		window_sec=60,
		key_type="ip",
		message=_("Too many failed login attempts from your network. Please wait a minute."),
	)


def log_unhandled_project_wiki_response(response=None, request=None):
	"""after_request hook: capture unexpected 500 errors and failed /api/method/login attempts."""
	try:
		if not response or not request:
			return
		path = str(getattr(request, "path", "") or "")
		status = int(getattr(response, "status_code", 200) or 200)

		if path == "/api/method/login" and status == 401:
			record_rate_limit_failure("login_ip_fail", limit=20, window_sec=60, key_type="ip")
			return

		if not (path.startswith("/api/method/project_wiki.") or path.startswith("/project-wiki")):
			return
		if status >= 500:
			resp_meta = getattr(frappe.local, "response", None) or {}
			exc_type = resp_meta.get("exc_type") or "HTTP500"
			log_wiki_error(
				source=f"http.{path}",
				description=f"Unhandled server error ({status} / {exc_type}) on Project Wiki route",
				context={"status_code": status, "method": getattr(request, "method", "")},
				level="ERROR",
				include_traceback=True,
			)
	except Exception:
		pass


@frappe.whitelist()
def log_client_error(source="frontend", description="Client error", context=None):
	"""Authenticated, rate-limited endpoint so UI pages can report unexpected JS/API failures safely."""
	user = getattr(getattr(frappe, "session", None), "user", None)
	if not user or user == "Guest":
		return {"logged": False}

	enforce_rate_limit("client_error_log", limit=15, window_sec=60, key_type="user")

	parsed_ctx = {}
	if isinstance(context, str):
		try:
			parsed_ctx = json.loads(context)
		except ValueError:
			parsed_ctx = {"raw": context[:200]}
	elif isinstance(context, dict):
		parsed_ctx = context

	clean_src = str(source or "frontend")[:100]
	clean_desc = str(description or "Unexpected UI error")[:400]
	log_wiki_error(
		source=f"client.{clean_src}",
		description=clean_desc,
		context=parsed_ctx,
		level="ERROR",
		include_traceback=False,
	)
	return {"logged": True}
