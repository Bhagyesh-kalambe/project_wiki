(function () {
	'use strict';

	function isProjectWikiPage() {
		const path = document.body?.getAttribute('data-path') || window.location.pathname || '';
		return path.startsWith('project-wiki') || path.startsWith('/project-wiki');
	}

	function isUserLoggedIn() {
		if (document.body?.getAttribute('frappe-session-status') === 'logged-in') return true;
		if (window.frappe?.session?.user && frappe.session.user !== 'Guest') return true;
		const uid = window.frappe?.get_cookie ? frappe.get_cookie('user_id') : '';
		return Boolean(uid && uid !== 'Guest');
	}

	function escapeHtml(str) {
		return String(str || '')
			.replace(/&/g, '&amp;')
			.replace(/</g, '&lt;')
			.replace(/>/g, '&gt;')
			.replace(/"/g, '&quot;');
	}

	function targetUrl(n) {
		if (!n.document) return '/project-wiki';
		let url = '/project-wiki/document?name=' + encodeURIComponent(n.document);
		if (n.notification_type === 'Comment' || (n.notification_type === 'Mention' && n.reference_name)) {
			url += '&open=comments';
		} else if (n.notification_type === 'Suggestion' || n.notification_type === 'Suggestion Review') {
			url += '&open=suggestions';
		}
		return url;
	}

	function initNotifications() {
		if (!isProjectWikiPage() || !isUserLoggedIn()) return;
		if (document.getElementById('pw-notif-wrap')) return;

		const navRight =
			document.querySelector('.navbar .navbar-nav.ml-auto') ||
			document.querySelector('.navbar .navbar-collapse .navbar-nav:last-child') ||
			document.querySelector('.navbar > .container');
		if (!navRight) return;

		const wrap = document.createElement(navRight.tagName === 'UL' ? 'li' : 'div');
		wrap.id = 'pw-notif-wrap';
		wrap.className = 'nav-item pw-notif-wrap';
		wrap.innerHTML = `
			<button type="button" class="pw-notif-btn" id="pw-notif-btn" title="Notifications" aria-label="Notifications">
				<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
					<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"></path>
					<path d="M13.73 21a2 2 0 0 1-3.46 0"></path>
				</svg>
				<span class="pw-notif-count" id="pw-notif-count" style="display:none;">0</span>
			</button>
			<div class="pw-notif-dropdown" id="pw-notif-dropdown" style="display:none;">
				<div class="pw-notif-head">
					<span>Notifications</span>
					<button type="button" class="pw-notif-mark-all" id="pw-notif-mark-all">Mark all read</button>
				</div>
				<div class="pw-notif-list" id="pw-notif-list">
					<div class="pw-notif-empty">Loading...</div>
				</div>
			</div>
		`;

		const avatarEl = navRight.querySelector('#website-post-login');
		if (avatarEl) {
			navRight.insertBefore(wrap, avatarEl);
		} else if (navRight.tagName === 'UL') {
			navRight.insertBefore(wrap, navRight.firstChild);
		} else {
			navRight.appendChild(wrap);
		}

		const btn = document.getElementById('pw-notif-btn');
		const dropdown = document.getElementById('pw-notif-dropdown');
		const countEl = document.getElementById('pw-notif-count');
		const listEl = document.getElementById('pw-notif-list');
		const markAllBtn = document.getElementById('pw-notif-mark-all');

		function renderList(data) {
			const unread = data.unread_count || 0;
			if (unread > 0) {
				countEl.textContent = unread > 99 ? '99+' : String(unread);
				countEl.style.display = 'inline-flex';
			} else {
				countEl.style.display = 'none';
			}

			const rows = data.notifications || [];
			if (!rows.length) {
				listEl.innerHTML = '<div class="pw-notif-empty">No notifications yet.</div>';
				return;
			}

			listEl.innerHTML = rows
				.map(
					(n) => `
				<a href="${targetUrl(n)}" class="pw-notif-item ${n.is_read ? '' : 'unread'}" data-name="${escapeHtml(n.name)}">
					<div class="pw-notif-title">${escapeHtml(n.title)}</div>
					<div class="pw-notif-meta-row">
						<span class="pw-notif-proj">${escapeHtml(n.project_name || n.project || 'Personal Workspace')}</span>
						<span class="pw-notif-time">${frappe.datetime ? frappe.datetime.prettyDate(n.modified) : ''}</span>
					</div>
				</a>
			`
				)
				.join('');

			listEl.querySelectorAll('.pw-notif-item').forEach((item) => {
				item.addEventListener('click', function (e) {
					const name = this.dataset.name;
					const href = this.getAttribute('href');
					if (name && this.classList.contains('unread')) {
						e.preventDefault();
						frappe.call({
							method: 'project_wiki.api.notifications.mark_notification_read',
							args: { name },
							callback: () => {
								window.location.href = href;
							},
							error: () => {
								window.location.href = href;
							},
						});
					}
				});
			});
		}

		function fetchNotifications() {
			frappe.call({
				method: 'project_wiki.api.notifications.get_my_notifications',
				args: { limit: 25 },
				quiet: true,
				callback: (r) => {
					if (r.message) renderList(r.message);
				},
			});
		}

		btn.addEventListener('click', (e) => {
			e.stopPropagation();
			const open = dropdown.style.display === 'none';
			dropdown.style.display = open ? 'block' : 'none';
			if (open) fetchNotifications();
		});

		markAllBtn.addEventListener('click', (e) => {
			e.stopPropagation();
			frappe.call({
				method: 'project_wiki.api.notifications.mark_all_notifications_read',
				callback: fetchNotifications,
			});
		});

		document.addEventListener('click', (e) => {
			if (!wrap.contains(e.target)) {
				dropdown.style.display = 'none';
			}
		});

		fetchNotifications();
		setInterval(() => {
			if (document.visibilityState === 'visible') {
				fetchNotifications();
			}
		}, 30000);

		window.ProjectWikiNotifications = { refresh: fetchNotifications };
	}

	if (window.frappe && frappe.ready) {
		frappe.ready(initNotifications);
	} else {
		document.addEventListener('DOMContentLoaded', initNotifications);
	}
})();
