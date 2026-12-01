app_name = "project_wiki"
app_title = "Project Wiki"
app_publisher = "Promot"
app_description = "Project-Based Wiki and Documentation Management Application"
app_email = "admin@example.com"
app_license = "mit"

# Register whitelisted API modules at app import time
from project_wiki.api import auth as _auth  # noqa: F401
from project_wiki.api import comments as _comments  # noqa: F401
from project_wiki.api import documents as _documents  # noqa: F401
from project_wiki.api import notifications as _notifications  # noqa: F401
from project_wiki.api import projects as _projects  # noqa: F401
from project_wiki.api import sharing as _sharing  # noqa: F401
from project_wiki.api.sync import promot_sync as _promot_sync  # noqa: F401
from project_wiki import security as _security  # noqa: F401

add_to_apps_screen = [
	{
		"name": "project_wiki",
		"logo": "/assets/frappe/images/frappe-framework-logo.svg",
		"title": "Project Wiki",
		"route": "/project-wiki",
	}
]

home_page = "project-wiki"
website_user_home_page = "project-wiki"
brand_html = "Wiki"
web_include_css = ["project_wiki.bundle.css"]
web_include_js = ["project_wiki.bundle.js"]

before_request = [
	"project_wiki.permissions.enforce_admin_only_desk",
	"project_wiki.security.enforce_standard_login_ip_guard",
]
after_request = ["project_wiki.security.log_unhandled_project_wiki_response"]

after_install = "project_wiki.install.after_install"
after_migrate = "project_wiki.install.after_migrate"

permission_query_conditions = {
	"Wiki Project": "project_wiki.permissions.get_wiki_project_conditions",
	"Wiki Project Member": "project_wiki.permissions.get_wiki_project_member_conditions",
	"Wiki Space": "project_wiki.permissions.get_wiki_space_conditions",
	"Wiki Document": "project_wiki.permissions.get_wiki_document_conditions",
	"Wiki Document Share": "project_wiki.permissions.get_wiki_document_share_conditions",
	"Wiki Document Comment": "project_wiki.permissions.get_wiki_document_comment_conditions",
	"Wiki Document Suggestion": "project_wiki.permissions.get_wiki_document_suggestion_conditions",
	"Wiki Document Version": "project_wiki.permissions.get_wiki_document_version_conditions",
	"Wiki Notification": "project_wiki.permissions.get_wiki_notification_conditions",
}

has_permission = {
	"Wiki Project": "project_wiki.permissions.has_wiki_project_permission",
	"Wiki Project Member": "project_wiki.permissions.has_wiki_project_member_permission",
	"Wiki Space": "project_wiki.permissions.has_wiki_space_permission",
	"Wiki Document": "project_wiki.permissions.has_wiki_document_permission",
	"Wiki Document Share": "project_wiki.permissions.has_wiki_document_share_permission",
	"Wiki Document Comment": "project_wiki.permissions.has_wiki_document_comment_permission",
	"Wiki Document Suggestion": "project_wiki.permissions.has_wiki_document_suggestion_permission",
	"Wiki Document Version": "project_wiki.permissions.has_wiki_document_version_permission",
	"Wiki Notification": "project_wiki.permissions.has_wiki_notification_permission",
}

scheduler_events = {
	"hourly": [
		"project_wiki.api.sync.promot_sync.run_scheduled_sync",
	],
}

doc_events = {
	"Wiki Project Member": {
		"after_insert": "project_wiki.cache.on_project_member_change",
		"on_update": "project_wiki.cache.on_project_member_change",
		"on_trash": "project_wiki.cache.on_project_member_change",
	},
	"User": {
		"on_update": "project_wiki.cache.invalidate_user_name_cache",
	},
}
