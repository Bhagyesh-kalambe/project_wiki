import base64
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from urllib.parse import quote
import uuid

from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import serialization
import frappe
from frappe import _
from frappe.utils import cint, validate_email_address
import jwt
from jwt.exceptions import (
	ExpiredSignatureError,
	InvalidAudienceError,
	InvalidIssuerError,
	InvalidTokenError,
)

from project_wiki.permissions import is_admin
from project_wiki.security import (
	check_rate_limit_blocked,
	clear_rate_limit,
	enforce_rate_limit,
	log_wiki_error,
	record_rate_limit_failure,
)

DEFAULT_SSO_ISSUER = "ProMot"
DEFAULT_SSO_AUDIENCE = "Promot Wiki"
DEFAULT_CLOCK_SKEW_SECONDS = 30
EDITOR_SSO_ROLES = {
	"pm",
	"project manager",
	"project executive",
	"tech lead",
	"solution architecture",
	"ba",
	"business analyst",
	"editor",
	"knowledge base editor",
	"manager",
}


def _extract_request_token(token=None):
	if token:
		return str(token).strip()
	req = getattr(frappe, "request", None) or getattr(frappe.local, "request", None)
	if req and hasattr(req, "get_json"):
		data = req.get_json(silent=True) or {}
		if isinstance(data, dict) and data.get("token"):
			return str(data["token"]).strip()
	form_token = (getattr(frappe, "form_dict", None) or {}).get("token")
	if form_token:
		return str(form_token).strip()
	return None


def _normalize_base64_token(token):
	raw = (token or "").strip().replace("\n", "").replace("\r", "").replace(" ", "+")
	pad = len(raw) % 4
	if pad:
		raw += "=" * (4 - pad)
	return raw


def _decode_base64_bytes(token):
	norm = _normalize_base64_token(token)
	try:
		return base64.b64decode(norm, validate=True)
	except (binascii.Error, ValueError):
		try:
			return base64.urlsafe_b64decode(norm)
		except (binascii.Error, ValueError):
			frappe.throw(_("Invalid SSO token encoding."), frappe.AuthenticationError)


def _get_parent_aes_key_variants(key_value):
	"""Build safe AES key variants (16/24/32 bytes) from configured parent_token_aes_key."""
	if not key_value:
		return []
	variants = []
	seen = set()

	def _add(key_bytes):
		if key_bytes and len(key_bytes) in (16, 24, 32) and key_bytes not in seen:
			seen.add(key_bytes)
			variants.append(key_bytes)

	try:
		decoded_key = base64.b64decode(_normalize_base64_token(key_value))
		_add(decoded_key)
		_add(decoded_key[:16])
	except (binascii.Error, ValueError):
		pass

	utf8_key = str(key_value).encode("utf-8")
	_add(utf8_key[:32] if len(utf8_key) >= 32 else utf8_key.ljust(32, b"\0"))
	_add(utf8_key[:16] if len(utf8_key) >= 16 else utf8_key.ljust(16, b"\0"))
	_add(hashlib.sha256(utf8_key).digest())
	return variants


def _unpad_pkcs7(padded_plaintext):
	unpadder = sym_padding.PKCS7(128).unpadder()
	return unpadder.update(padded_plaintext) + unpadder.finalize()


def _aes_cbc_decrypt(key_bytes, iv_bytes, ciphertext):
	cipher = Cipher(algorithms.AES(key_bytes), modes.CBC(iv_bytes))
	decryptor = cipher.decryptor()
	return _unpad_pkcs7(decryptor.update(ciphertext) + decryptor.finalize())


def _aes_gcm_decrypt(key_bytes, nonce_bytes, ciphertext_with_tag):
	return AESGCM(key_bytes).decrypt(nonce_bytes, ciphertext_with_tag, None)


def _decode_json_bytes(plaintext):
	for encoding in ("utf-8", "utf-16-le", "utf-16"):
		try:
			text = plaintext.decode(encoding).strip().lstrip("\ufeff")
			data = json.loads(text)
			if isinstance(data, dict):
				return data
		except (UnicodeDecodeError, ValueError):
			continue
	raise ValueError("Decrypted token is not valid JSON.")


def _encrypt_aes_gcm_token(payload, key_value):
	variants = _get_parent_aes_key_variants(key_value)
	if not variants:
		frappe.throw(_("Invalid parent_token_aes_key configuration."))
	key_bytes = variants[0]
	plaintext = json.dumps(payload).encode("utf-8")
	nonce = os.urandom(12)
	ciphertext = AESGCM(key_bytes).encrypt(nonce, plaintext, None)
	return base64.urlsafe_b64encode(nonce + ciphertext).decode("utf-8")


def _decrypt_aes_parent_token(token, settings):
	key_value = frappe.conf.get("parent_token_aes_key") or frappe.conf.get("sso_aes_key")
	if not key_value:
		frappe.throw(_("AES SSO key is not configured on this server."), frappe.AuthenticationError)

	encrypted_bytes = _decode_base64_bytes(token)
	key_variants = _get_parent_aes_key_variants(key_value)
	configured_iv = frappe.conf.get("parent_token_aes_iv")

	attempts = []
	if configured_iv:
		iv_bytes = configured_iv.encode("utf-8") if len(configured_iv) == 16 else _decode_base64_bytes(configured_iv)
		for key_bytes in key_variants:
			attempts.append(lambda k=key_bytes, iv=iv_bytes: _aes_gcm_decrypt(k, iv, encrypted_bytes))
			if len(encrypted_bytes) % 16 == 0:
				attempts.append(lambda k=key_bytes, iv=iv_bytes: _aes_cbc_decrypt(k, iv, encrypted_bytes))
	else:
		utf8_iv = str(key_value)[:16].ljust(16, "\0").encode("utf-8")
		for key_bytes in key_variants:
			if len(encrypted_bytes) > 28:
				attempts.append(lambda k=key_bytes: _aes_gcm_decrypt(k, encrypted_bytes[:12], encrypted_bytes[12:]))
			if len(encrypted_bytes) > 32:
				attempts.append(lambda k=key_bytes: _aes_gcm_decrypt(k, encrypted_bytes[:16], encrypted_bytes[16:]))
			if len(encrypted_bytes) > 16 and len(encrypted_bytes[16:]) % 16 == 0:
				attempts.append(lambda k=key_bytes: _aes_cbc_decrypt(k, encrypted_bytes[:16], encrypted_bytes[16:]))
			if len(encrypted_bytes) % 16 == 0:
				attempts.append(lambda k=key_bytes: _aes_cbc_decrypt(k, k[:16], encrypted_bytes))
				attempts.append(lambda k=key_bytes, iv=utf8_iv: _aes_cbc_decrypt(k, iv, encrypted_bytes))

	for fn in attempts:
		try:
			return _decode_json_bytes(fn())
		except Exception:
			continue

	frappe.throw(_("Unable to decrypt SSO token."), frappe.AuthenticationError)


def _split_csv_values(val, default):
	items = [x.strip() for x in str(val or "").split(",") if x.strip()]
	return items or [default]


def _verify_jwt_token(token, settings):
	try:
		header = jwt.get_unverified_header(token)
	except InvalidTokenError:
		frappe.throw(_("Malformed JWT SSO token."), frappe.AuthenticationError)

	alg = (header.get("alg") or "").upper()
	if alg not in ("RS256", "HS256"):
		frappe.throw(_("Unsupported JWT algorithm: {0}.").format(alg or "unknown"), frappe.AuthenticationError)

	issuers = _split_csv_values(settings.issuer, DEFAULT_SSO_ISSUER)
	audiences = _split_csv_values(settings.audience, DEFAULT_SSO_AUDIENCE)
	leeway = max(0, min(cint(settings.token_expiry or DEFAULT_CLOCK_SKEW_SECONDS), 300))

	if alg == "RS256":
		key = (settings.public_key or "").strip() or frappe.conf.get("sso_public_key")
		if not key:
			frappe.throw(_("RS256 public key is not configured in Wiki SSO Settings."), frappe.AuthenticationError)
	else:
		key = frappe.conf.get("sso_jwt_secret") or frappe.conf.get("jwt_secret")
		if not key:
			frappe.throw(_("HS256 secret is not configured in site_config.json."), frappe.AuthenticationError)

	try:
		return jwt.decode(
			token,
			key,
			algorithms=[alg],
			issuer=issuers[0] if len(issuers) == 1 else issuers,
			audience=audiences,
			leeway=leeway,
			options={"require": ["exp", "jti"]},
		)
	except ExpiredSignatureError:
		frappe.throw(_("SSO token has expired. Please launch Wiki again from ProMot."), frappe.AuthenticationError)
	except InvalidIssuerError:
		frappe.throw(_("Invalid SSO token issuer."), frappe.AuthenticationError)
	except InvalidAudienceError:
		frappe.throw(_("Invalid SSO token audience."), frappe.AuthenticationError)
	except InvalidTokenError:
		frappe.throw(_("Invalid or tampered SSO token signature."), frappe.AuthenticationError)


def _parse_and_validate_claims(raw_payload, settings, require_time_and_issuer=False):
	if not isinstance(raw_payload, dict):
		frappe.throw(_("Invalid SSO payload."), frappe.AuthenticationError)

	uid = str(
		raw_payload.get("uid")
		or raw_payload.get("Uid")
		or raw_payload.get("UserId")
		or raw_payload.get("userid")
		or ""
	).strip()
	email = str(raw_payload.get("email") or raw_payload.get("Email") or "").strip().lower()
	name = str(
		raw_payload.get("name")
		or raw_payload.get("Name")
		or raw_payload.get("user_name")
		or raw_payload.get("User_Name")
		or raw_payload.get("Employee_Name")
		or ""
	).strip()
	jti = str(raw_payload.get("jti") or raw_payload.get("Jti") or raw_payload.get("JTI") or "").strip()

	raw_roles = raw_payload.get("roles") or raw_payload.get("Roles") or []
	if isinstance(raw_roles, str):
		roles = [r.strip() for r in raw_roles.split(",") if r.strip()]
	elif isinstance(raw_roles, (list, tuple, set)):
		roles = [str(r).strip() for r in raw_roles if str(r).strip()]
	else:
		roles = []

	if not jti:
		frappe.throw(_("SSO token is missing unique jti."), frappe.AuthenticationError)
	if not email and not uid:
		frappe.throw(_("SSO token must include email or uid."), frappe.AuthenticationError)
	if email and not validate_email_address(email, throw=False):
		frappe.throw(_("SSO token contains an invalid email address."), frappe.AuthenticationError)

	if require_time_and_issuer:
		issuers = set(_split_csv_values(settings.issuer, DEFAULT_SSO_ISSUER))
		audiences = set(_split_csv_values(settings.audience, DEFAULT_SSO_AUDIENCE))
		iss = str(raw_payload.get("iss") or "").strip()
		aud = raw_payload.get("aud")
		if iss not in issuers:
			frappe.throw(_("Invalid SSO token issuer."), frappe.AuthenticationError)
		aud_vals = {str(a).strip() for a in aud} if isinstance(aud, (list, tuple, set)) else {str(aud or "").strip()}
		if not (aud_vals & audiences):
			frappe.throw(_("Invalid SSO token audience."), frappe.AuthenticationError)

		now_ts = int(datetime.now(timezone.utc).timestamp())
		leeway = max(0, min(cint(settings.token_expiry or DEFAULT_CLOCK_SKEW_SECONDS), 300))
		exp_raw = raw_payload.get("exp")
		iat_raw = raw_payload.get("iat")
		if exp_raw is not None:
			try:
				exp_ts = int(exp_raw)
			except (TypeError, ValueError):
				frappe.throw(_("Invalid SSO token expiry claim."), frappe.AuthenticationError)
			if now_ts > exp_ts + leeway:
				frappe.throw(_("SSO token has expired. Please launch Wiki again from ProMot."), frappe.AuthenticationError)
		elif iat_raw is not None:
			try:
				iat_ts = int(iat_raw)
			except (TypeError, ValueError):
				frappe.throw(_("Invalid SSO token issued-at claim."), frappe.AuthenticationError)
			ttl = max(60, cint(settings.token_expiry or 300))
			if now_ts > iat_ts + ttl:
				frappe.throw(_("SSO token has expired. Please launch Wiki again from ProMot."), frappe.AuthenticationError)
		else:
			frappe.throw(_("SSO token is missing expiry timestamp."), frappe.AuthenticationError)

	return {
		"uid": uid,
		"email": email,
		"name": name,
		"roles": roles,
		"jti": jti,
	}


def _split_full_name(full_name, fallback_email):
	parts = (full_name or "").strip().split()
	if not parts:
		return (fallback_email.split("@")[0] if fallback_email else "User"), ""
	if len(parts) == 1:
		return parts[0], ""
	return parts[0], " ".join(parts[1:])


def _derive_wiki_roles_from_sso(sso_roles):
	"""Map ProMot SSO roles safely to baseline Website User Wiki roles (never Desk/System Manager)."""
	normalized = {" ".join(r.lower().split()) for r in (sso_roles or [])}
	base_roles = []
	if normalized & EDITOR_SSO_ROLES and frappe.db.exists("Role", "Knowledge Base Editor"):
		base_roles.append("Knowledge Base Editor")
	if frappe.db.exists("Role", "Knowledge Base Contributor"):
		base_roles.append("Knowledge Base Contributor")
	return base_roles


def _resolve_or_provision_sso_user(claims, settings):
	uid = claims["uid"]
	email = claims["email"]
	target_name = None

	if email:
		target_name = frappe.db.get_value("User", email, "name")
		if not target_name:
			target_name = frappe.db.get_value("User", {"email": email}, "name")

	if not target_name and uid:
		target_name = frappe.db.get_value("User", {"pw_external_user_id": uid}, "name")
		if not target_name and uid.isdigit():
			target_name = frappe.db.get_value("User", {"pw_employee_id": int(uid)}, "name")

	if target_name in ("Administrator", "Guest"):
		frappe.throw(_("SSO login is not permitted for system accounts."), frappe.PermissionError)

	desired_roles = _derive_wiki_roles_from_sso(claims["roles"])

	if target_name:
		user_doc = frappe.get_doc("User", target_name)
		if not cint(user_doc.enabled):
			frappe.throw(_("Your user account is disabled. Please contact administrator."), frappe.PermissionError)

		changed = False
		if uid and not user_doc.get("pw_external_user_id"):
			user_doc.set("pw_external_user_id", uid)
			changed = True
		if uid and uid.isdigit() and not user_doc.get("pw_employee_id"):
			user_doc.set("pw_employee_id", int(uid))
			changed = True

		existing_roles = {r.role for r in user_doc.roles}
		for role in desired_roles:
			if role not in existing_roles:
				user_doc.append("roles", {"role": role})
				changed = True

		if "System Manager" not in existing_roles:
			filtered_roles = [r for r in user_doc.roles if r.role != "Desk User"]
			if len(filtered_roles) != len(user_doc.roles):
				user_doc.set("roles", filtered_roles)
				changed = True

		if changed:
			user_doc.flags.ignore_password_policy = True
			user_doc.save(ignore_permissions=True)
		return user_doc.name

	if not cint(settings.auto_create_users):
		frappe.throw(
			_("Your user account is not provisioned in Project Wiki yet. Please wait for sync or contact administrator."),
			frappe.PermissionError,
		)

	if not email:
		frappe.throw(_("Email is required to auto-provision a new user."), frappe.AuthenticationError)

	first_name, last_name = _split_full_name(claims["name"], email)
	user_doc = frappe.get_doc({
		"doctype": "User",
		"email": email,
		"first_name": first_name,
		"last_name": last_name,
		"enabled": 1,
		"user_type": "Website User",
		"send_welcome_email": 0,
		"pw_external_user_id": uid or None,
		"pw_employee_id": int(uid) if (uid and uid.isdigit()) else None,
		"roles": [{"role": r} for r in desired_roles],
	})
	user_doc.flags.ignore_password_policy = True
	user_doc.flags.no_welcome_mail = True
	user_doc.insert(ignore_permissions=True)
	return user_doc.name


def _record_sso_token_log(claims, user_name, settings, mode_label):
	if frappe.db.exists("Wiki SSO Token Log", {"jti": claims["jti"]}):
		frappe.throw(_("This SSO link has already been used. Please launch Wiki again from ProMot."), frappe.AuthenticationError)

	req_ip = getattr(frappe.local, "request_ip", None) or ""
	try:
		frappe.get_doc({
			"doctype": "Wiki SSO Token Log",
			"jti": claims["jti"],
			"user_id": user_name,
			"email": claims["email"] or user_name,
			"provider": settings.sso_provider or mode_label,
			"status": "Success",
			"ip_address": req_ip[:64],
		}).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		frappe.throw(_("This SSO link has already been used. Please launch Wiki again from ProMot."), frappe.AuthenticationError)


def _render_sso_error_page(title, message, status_code=401):
	frappe.clear_messages()
	frappe.local.response.http_status_code = status_code
	frappe.respond_as_web_page(
		title,
		f"""
		<div style="max-width: 560px; margin: 56px auto; padding: 28px; border: 1px solid #e2e8f0; border-radius: 12px; font-family: Arial, sans-serif; text-align: center; background: #fff;">
			<h2 style="margin: 0 0 10px; color: #0f172a;">{frappe.utils.escape_html(title)}</h2>
			<p style="margin: 0 0 20px; color: #475569; line-height: 1.5;">{frappe.utils.escape_html(message)}</p>
			<a href="/login" style="display: inline-block; padding: 9px 18px; background: #2563eb; color: #fff; text-decoration: none; border-radius: 6px; font-weight: 600;">Go to Login</a>
		</div>
		""",
	)


def _is_test_token_allowed():
	if getattr(frappe.flags, "in_test", False):
		return True
	if cint(frappe.conf.get("developer_mode")) or cint(frappe.conf.get("allow_tests")):
		return True
	user = getattr(frappe.session, "user", None)
	return bool(user and user != "Guest" and is_admin(user))


def _build_test_claims(email, uid=None, name=None, roles=None, expiry_seconds=60):
	if not email or not validate_email_address(email, throw=False):
		frappe.throw(_("Valid email parameter is required."))
	now = datetime.now(timezone.utc)
	info = frappe.db.get_value(
		"User",
		email,
		["name", "full_name", "pw_external_user_id", "pw_employee_id"],
		as_dict=True,
	)
	resolved_uid = uid or (info.pw_external_user_id if info and info.pw_external_user_id else (str(info.pw_employee_id) if info and info.pw_employee_id else "TEST-UID"))
	resolved_name = name or (info.full_name if info and info.full_name else email.split("@")[0])
	settings = frappe.get_single("Wiki SSO Settings")
	issuer = _split_csv_values(settings.issuer, DEFAULT_SSO_ISSUER)[0]
	audience = _split_csv_values(settings.audience, DEFAULT_SSO_AUDIENCE)[0]
	ttl = max(30, min(cint(expiry_seconds or 60), 3600))
	return {
		"uid": str(resolved_uid),
		"email": email.strip().lower(),
		"name": resolved_name,
		"roles": roles if isinstance(roles, list) else ["Project Manager"],
		"jti": str(uuid.uuid4()),
		"iat": int(now.timestamp()),
		"exp": int((now + timedelta(seconds=ttl)).timestamp()),
		"iss": issuer,
		"aud": audience,
	}


@frappe.whitelist(allow_guest=True)
def sso_login(token=None):
	"""
	SSO landing endpoint called when ProMot redirects a user to Project Wiki.
	Supports signed JWT (RS256/HS256) and AES-encrypted parent tokens (AES-GCM / AES-CBC).
	Creates an authenticated Frappe session and redirects to /project-wiki.
	"""
	check_rate_limit_blocked(
		"sso_fail_ip",
		limit=15,
		window_sec=60,
		key_type="ip",
		message=_("Too many invalid SSO attempts. Please wait a minute before trying again."),
	)
	settings = frappe.get_single("Wiki SSO Settings")
	if not cint(settings.enabled):
		_render_sso_error_page(
			_("SSO Not Enabled"),
			_("SSO is not enabled yet. Please sign in using standard login."),
			status_code=501,
		)
		return

	raw_token = _extract_request_token(token)
	if not raw_token:
		_render_sso_error_page(_("Authentication Failed"), _("SSO token is required."), status_code=400)
		return

	try:
		if raw_token.count(".") == 2:
			raw_payload = _verify_jwt_token(raw_token, settings)
			claims = _parse_and_validate_claims(raw_payload, settings, require_time_and_issuer=False)
			mode_label = "JWT"
		else:
			raw_payload = _decrypt_aes_parent_token(raw_token, settings)
			claims = _parse_and_validate_claims(raw_payload, settings, require_time_and_issuer=True)
			mode_label = "AES"

		user_name = _resolve_or_provision_sso_user(claims, settings)
		_record_sso_token_log(claims, user_name, settings, mode_label)

		# Kick off background sync if user has no project memberships yet
		if not getattr(frappe.flags, "in_test", False) and frappe.conf.get("promot_api_key"):
			has_membership = frappe.db.exists("Wiki Project Member", {"user": user_name, "still_involved": 1})
			if not has_membership:
				try:
					frappe.enqueue("project_wiki.api.sync.promot_sync.sync_all", queue="long", dry_run=False)
				except Exception:
					pass

		login_mgr = getattr(frappe.local, "login_manager", None)
		req = getattr(frappe.local, "request", None)
		if login_mgr is not None:
			login_mgr.login_as(user_name)
		elif req is not None and hasattr(req, "cookies"):
			from frappe.auth import LoginManager

			LoginManager().login_as(user_name)
		else:
			frappe.set_user(user_name)
		frappe.db.commit()

		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = "/project-wiki"
		return {"success": True, "user": user_name, "redirect_to": "/project-wiki"}

	except (frappe.AuthenticationError, frappe.PermissionError, frappe.ValidationError) as exc:
		frappe.db.rollback()
		status = 403 if isinstance(exc, frappe.PermissionError) else 401
		record_rate_limit_failure("sso_fail_ip", limit=15, window_sec=60, key_type="ip")
		log_wiki_error(
			source="auth.sso_login",
			description=f"SSO verification failed: {str(exc)}",
			exc=exc,
			level="WARNING",
			include_traceback=False,
		)
		_render_sso_error_page(_("Authentication Failed"), str(exc), status_code=status)
	except Exception as exc:
		frappe.db.rollback()
		frappe.log_error(frappe.get_traceback(), "Project Wiki SSO Login Failed")
		log_wiki_error(
			source="auth.sso_login",
			description="Unexpected error during SSO authentication flow",
			exc=exc,
			level="ERROR",
			include_traceback=True,
		)
		_render_sso_error_page(
			_("Authentication Failed"),
			_("An unexpected error occurred while verifying your SSO session."),
			status_code=500,
		)


@frappe.whitelist(allow_guest=True)
def sso_callback(token=None):
	"""Alias for sso_login to preserve backwards compatibility with earlier callback URLs."""
	return sso_login(token=token)


@frappe.whitelist(allow_guest=True)
def generate_test_parent_token(email, uid=None, name=None, roles=None, expiry_seconds=60):
	"""Dev/Admin helper to generate an AES-GCM parent token and test sso_login URL."""
	enforce_rate_limit("sso_test_token", limit=20, window_sec=60, key_type="ip")
	if not _is_test_token_allowed():
		frappe.throw(_("Test token generation is disabled in production."), frappe.PermissionError)

	key_value = frappe.conf.get("parent_token_aes_key") or frappe.conf.get("sso_aes_key")
	if not key_value:
		frappe.throw(_("Configure parent_token_aes_key in site_config.json to generate AES parent tokens."))

	parsed_roles = json.loads(roles) if isinstance(roles, str) and roles.strip().startswith("[") else roles
	claims = _build_test_claims(email, uid=uid, name=name, roles=parsed_roles, expiry_seconds=expiry_seconds)
	token = _encrypt_aes_gcm_token(claims, key_value)
	return {
		"token_type": "AES-GCM",
		"token": token,
		"sso_url": f"/api/method/project_wiki.api.auth.sso_login?token={quote(token)}",
		"payload": claims,
	}


@frappe.whitelist(allow_guest=True)
def generate_test_sso_token(email, uid=None, name=None, roles=None, expiry_seconds=60, algorithm="RS256"):
	"""Dev/Admin helper to generate an RS256 or HS256 JWT token and test sso_login URL."""
	enforce_rate_limit("sso_test_token", limit=20, window_sec=60, key_type="ip")
	if not _is_test_token_allowed():
		frappe.throw(_("Test token generation is disabled in production."), frappe.PermissionError)

	parsed_roles = json.loads(roles) if isinstance(roles, str) and roles.strip().startswith("[") else roles
	claims = _build_test_claims(email, uid=uid, name=name, roles=parsed_roles, expiry_seconds=expiry_seconds)
	alg = (algorithm or "RS256").upper()

	if alg == "HS256":
		secret = frappe.conf.get("sso_jwt_secret") or frappe.conf.get("jwt_secret")
		if not secret:
			frappe.throw(_("Configure sso_jwt_secret in site_config.json to generate HS256 test tokens."))
		token = jwt.encode(claims, secret, algorithm="HS256")
	elif alg == "RS256":
		priv_pem = frappe.conf.get("sso_test_private_key")
		if not priv_pem:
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
			# Store generated test keypair only in site config / test settings when testing locally
			token = jwt.encode(claims, priv_pem, algorithm="RS256")
			return {
				"token_type": "RS256",
				"token": token,
				"public_key": pub_pem,
				"sso_url": f"/api/method/project_wiki.api.auth.sso_login?token={quote(token)}",
				"payload": claims,
			}
		token = jwt.encode(claims, priv_pem, algorithm="RS256")
	else:
		frappe.throw(_("Algorithm must be RS256 or HS256."))

	return {
		"token_type": alg,
		"token": token,
		"sso_url": f"/api/method/project_wiki.api.auth.sso_login?token={quote(token)}",
		"payload": claims,
	}


@frappe.whitelist(allow_guest=True)
def login(usr, pwd):
	"""Authenticate using Frappe's built-in login manager. Architecture is ready for future SSO providers."""
	clean_usr = str(usr or "").strip().lower()
	check_rate_limit_blocked(
		"login_ip_fail",
		limit=20,
		window_sec=60,
		key_type="ip",
		message=_("Too many failed login attempts from your network. Please wait a minute."),
	)
	if clean_usr:
		check_rate_limit_blocked(
			"login_acct_fail",
			limit=5,
			window_sec=60,
			key_type="ip",
			extra_key=clean_usr,
			message=_("Too many wrong password attempts for this account. Please wait a minute."),
		)
	try:
		login_mgr = getattr(frappe.local, "login_manager", None)
		if login_mgr is not None:
			login_mgr.authenticate(usr, pwd)
			login_mgr.post_login()
		else:
			from frappe.utils.password import check_password

			check_password(usr, pwd)
			frappe.set_user(usr)
		if clean_usr:
			clear_rate_limit("login_acct_fail", key_type="ip", extra_key=clean_usr)
		user = frappe.session.user
		info = frappe.db.get_value("User", user, ["full_name", "email", "user_image"], as_dict=True)
		return {
			"success": True,
			"user": user,
			"full_name": info.full_name if info else user,
			"email": info.email if info else user,
		}
	except frappe.AuthenticationError as exc:
		frappe.clear_messages()
		frappe.local.response.http_status_code = 401
		record_rate_limit_failure("login_ip_fail", limit=20, window_sec=60, key_type="ip")
		if clean_usr:
			record_rate_limit_failure("login_acct_fail", limit=5, window_sec=60, key_type="ip", extra_key=clean_usr)
		log_wiki_error(
			source="auth.login",
			description="Failed password login attempt",
			exc=exc,
			context={"attempted_user": clean_usr},
			level="WARNING",
			include_traceback=False,
		)
		return {"success": False, "message": _("Invalid username or password")}


@frappe.whitelist()
def get_current_user():
	"""Return current authenticated user profile."""
	user = frappe.session.user
	if not user or user == "Guest":
		return {"authenticated": False}
	info = frappe.db.get_value(
		"User",
		user,
		["full_name", "email", "user_image", "pw_employee_id", "pw_designation"],
		as_dict=True,
	)
	return {
		"authenticated": True,
		"user": user,
		"full_name": info.full_name if info else user,
		"email": info.email if info else user,
		"user_image": info.user_image if info else None,
		"employee_id": info.pw_employee_id if info else None,
		"designation": info.pw_designation if info else None,
		"roles": frappe.get_roles(user),
	}


@frappe.whitelist()
def logout():
	"""Logout current session."""
	frappe.local.login_manager.logout()
	return {"success": True}
