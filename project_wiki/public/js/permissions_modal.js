(function () {
	'use strict';

	let modalEl = null;
	let stylesInjected = false;
	let currentDoc = null;
	let permMatrix = null;
	let onUpdatedCb = null;

	function ensureStyles() {
		if (stylesInjected) return;
		stylesInjected = true;

		const style = document.createElement('style');
		style.textContent = `
			.pw-pm-overlay { position: fixed; inset: 0; background: rgba(15,23,42,0.5); display: none; align-items: center; justify-content: center; z-index: 1060; }
			.pw-pm-card { background: #fff; border-radius: 12px; width: 540px; max-width: 94vw; max-height: 85vh; display: flex; flex-direction: column; padding: 20px; box-shadow: 0 20px 40px rgba(15,23,42,0.2); }
			.pw-pm-head { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 12px; }
			.pw-pm-head h3 { margin: 0; font-size: 1.1rem; font-weight: 700; color: #0f172a; }
			.pw-pm-sub { font-size: 12px; color: #2563eb; font-weight: 600; margin-top: 2px; }
			.pw-pm-close { border: none; background: transparent; font-size: 1.1rem; cursor: pointer; color: #64748b; }
			.pw-pm-vis { display: flex; flex-direction: column; gap: 8px; padding: 10px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; margin-bottom: 12px; }
			.pw-pm-vis label { display: flex; gap: 8px; align-items: flex-start; margin: 0; font-size: 12.5px; cursor: pointer; font-weight: 400; }
			.pw-pm-vis input { margin-top: 3px; }
			.pw-pm-vis-desc { font-size: 11.5px; color: #64748b; }
			.pw-pm-list { overflow-y: auto; flex: 1; margin-top: 10px; max-height: 360px; }
			.pw-pm-row { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 8px 4px; border-bottom: 1px solid #f1f5f9; }
			.pw-pm-row:last-child { border-bottom: none; }
			.pw-pm-name { font-size: 13px; font-weight: 600; color: #0f172a; }
			.pw-pm-role { font-size: 11.5px; color: #64748b; }
			.pw-pm-sel {
				width: 124px !important; height: 30px; padding: 2px 26px 2px 8px; font-size: 12px; flex-shrink: 0;
				cursor: pointer; appearance: none; -webkit-appearance: none; -moz-appearance: none;
				background-color: #ffffff;
				background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%23475569' stroke-width='2.5' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpolyline points='6 9 12 15 18 9'/%3E%3C/svg%3E");
				background-repeat: no-repeat; background-position: right 8px center; background-size: 12px 12px;
			}
			.pw-pm-sel.has-access {
				border-color: #2563eb; background-color: #eff6ff; color: #1d4ed8; font-weight: 600;
				background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%231d4ed8' stroke-width='2.5' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpolyline points='6 9 12 15 18 9'/%3E%3C/svg%3E");
			}
			.pw-dots-wrap { position: relative; display: inline-flex; align-items: center; }
			.pw-dots-btn { border: 1px solid #e2e8f0; background: #fff; border-radius: 6px; width: 30px; height: 28px; cursor: pointer; font-weight: 700; color: #475569; line-height: 1; display: inline-flex; align-items: center; justify-content: center; }
			.pw-dots-btn:hover { background: #f1f5f9; color: #0f172a; }
			.pw-dots-menu { position: absolute; right: 0; top: 32px; min-width: 155px; background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; box-shadow: 0 10px 25px rgba(15,23,42,0.12); z-index: 100; display: none; padding: 4px; }
			.pw-dots-menu.open { display: block; }
			.pw-dots-item { display: block; width: 100%; text-align: left; border: none; background: transparent; padding: 7px 10px; border-radius: 6px; font-size: 13px; color: #1e293b; cursor: pointer; white-space: nowrap; }
			.pw-dots-item:hover { background: #f1f5f9; }
			.pw-dots-item.danger { color: #dc2626; }
		`;
		document.head.appendChild(style);
	}

	ensureStyles();

	function ensureModal() {
		ensureStyles();
		if (modalEl) return modalEl;

		modalEl = document.createElement('div');
		modalEl.className = 'pw-pm-overlay';
		modalEl.innerHTML = `
			<div class="pw-pm-card">
				<div class="pw-pm-head">
					<div>
						<h3 id="pw-pm-title">Document Permissions</h3>
						<div id="pw-pm-summary" class="pw-pm-sub">Loading...</div>
					</div>
					<button type="button" class="pw-pm-close" id="pw-pm-close">x</button>
				</div>
				<div class="pw-pm-vis">
					<label>
						<input type="radio" name="pw-pm-vis" value="1" />
						<div>
							<strong>Only selected members</strong>
							<div class="pw-pm-vis-desc">Only the owner and permitted members below can see this document.</div>
						</div>
					</label>
					<label id="pw-pm-vis-all">
						<input type="radio" name="pw-pm-vis" value="0" />
						<div>
							<strong>All project members</strong>
							<div class="pw-pm-vis-desc">All project members get Read access by default; customize below if needed.</div>
						</div>
					</label>
				</div>
				<input type="text" id="pw-pm-search" class="form-control input-sm" placeholder="Filter members by name or role..." />
				<div id="pw-pm-list" class="pw-pm-list"><p class="text-muted">Loading...</p></div>
			</div>
		`;
		document.body.appendChild(modalEl);

		modalEl.querySelector('#pw-pm-close').addEventListener('click', () => {
			modalEl.style.display = 'none';
		});
		modalEl.addEventListener('click', (e) => {
			if (e.target === modalEl) modalEl.style.display = 'none';
		});
		modalEl.querySelector('#pw-pm-search').addEventListener('input', renderList);
		modalEl.querySelectorAll('input[name="pw-pm-vis"]').forEach((rad) => {
			rad.addEventListener('change', function () {
				const restrictVal = Number(this.value);
				frappe.call({
					method: 'project_wiki.api.sharing.set_document_visibility',
					args: { document: currentDoc, restrict_access: restrictVal },
					callback: (r) => {
						if (r.message && permMatrix) {
							refreshMatrix();
							frappe.show_alert({
								message: restrictVal ? 'Restricted to selected members' : 'All project members granted Read access by default',
								indicator: 'green'
							});
							if (onUpdatedCb) onUpdatedCb();
						}
					}
				});
			});
		});

		return modalEl;
	}

	function renderList() {
		if (!modalEl || !permMatrix) return;
		const q = (modalEl.querySelector('#pw-pm-search').value || '').trim().toLowerCase();
		const isRestricted = Boolean(Number(permMatrix.restrict_access));
		const activeCount = permMatrix.members.filter((m) => m.permission_level !== 'None').length;
		const overrideCount = permMatrix.members.filter((m) => m.permission_level === 'Write' || m.permission_level === 'Review').length;
		const summary = modalEl.querySelector('#pw-pm-summary');
		if (isRestricted) {
			summary.textContent = activeCount
				? `Restricted: Owner + ${activeCount} member${activeCount === 1 ? '' : 's'}`
				: 'Private: Only owner can see this';
		} else {
			summary.textContent = overrideCount
				? `All project members: Read default (${overrideCount} Write/Review)`
				: 'All project members: Read access';
		}

		const rows = permMatrix.members.filter((m) => {
			if (!q) return true;
			return `${m.full_name} ${m.user} ${m.role}`.toLowerCase().includes(q);
		});

		const list = modalEl.querySelector('#pw-pm-list');
		if (!rows.length) {
			list.innerHTML = '<p class="text-muted" style="font-size:12.5px;">No matching members found.</p>';
			return;
		}

		list.innerHTML = rows.map((m) => {
			const effLevel = (!isRestricted && m.permission_level === 'None') ? 'Read' : m.permission_level;
			return `
			<div class="pw-pm-row">
				<div>
					<div class="pw-pm-name">${frappe.utils.escape_html(m.full_name)}</div>
					<div class="pw-pm-role">${frappe.utils.escape_html(m.role || m.user)}</div>
				</div>
				<select class="form-control pw-pm-sel ${effLevel !== 'None' ? 'has-access' : ''}" data-user="${frappe.utils.escape_html(m.user)}">
					${isRestricted ? `<option value="None" ${effLevel === 'None' ? 'selected' : ''}>No Access</option>` : ''}
					<option value="Read" ${effLevel === 'Read' ? 'selected' : ''}>Read</option>
					<option value="Write" ${effLevel === 'Write' ? 'selected' : ''}>Write</option>
					<option value="Review" ${effLevel === 'Review' ? 'selected' : ''}>Review</option>
				</select>
			</div>
		`;
		}).join('');

		list.querySelectorAll('.pw-pm-sel').forEach((sel) => {
			sel.addEventListener('change', function () {
				const targetUser = this.dataset.user;
				const level = this.value;
				const mObj = permMatrix.members.find((x) => x.user === targetUser);

				if (level === 'None') {
					frappe.call({
						method: 'project_wiki.api.sharing.revoke_share',
						args: { document: currentDoc, shared_with: targetUser },
						callback: () => {
							if (mObj) mObj.permission_level = 'None';
							renderList();
							frappe.show_alert({ message: 'Access removed', indicator: 'orange' });
							if (onUpdatedCb) onUpdatedCb();
						}
					});
				} else {
					frappe.call({
						method: 'project_wiki.api.sharing.share_document',
						args: { document: currentDoc, shared_with: targetUser, permission_level: level },
						callback: () => {
							if (mObj) mObj.permission_level = level;
							renderList();
							frappe.show_alert({ message: `Granted ${level} access`, indicator: 'green' });
							if (onUpdatedCb) onUpdatedCb();
						}
					});
				}
			});
		});
	}

	function refreshMatrix() {
		frappe.call({
			method: 'project_wiki.api.sharing.get_member_permissions_matrix',
			args: { document: currentDoc },
			callback: (r) => {
				if (!r.message) return;
				permMatrix = r.message;
				modalEl.querySelector('#pw-pm-vis-all').style.display = permMatrix.is_personal ? 'none' : 'flex';
				modalEl.querySelectorAll('input[name="pw-pm-vis"]').forEach((rad) => {
					rad.checked = Number(rad.value) === Number(permMatrix.restrict_access);
				});
				renderList();
			}
		});
	}

	function open(docName, docTitle, onUpdated) {
		ensureModal();
		currentDoc = docName;
		onUpdatedCb = onUpdated || null;
		modalEl.querySelector('#pw-pm-title').textContent = `Permissions: ${docTitle || docName}`;
		modalEl.querySelector('#pw-pm-search').value = '';
		modalEl.querySelector('#pw-pm-list').innerHTML = '<p class="text-muted">Loading members...</p>';
		modalEl.style.display = 'flex';
		refreshMatrix();
	}

	document.addEventListener('click', (e) => {
		if (!e.target.closest('.pw-dots-wrap')) {
			document.querySelectorAll('.pw-dots-menu.open').forEach((m) => m.classList.remove('open'));
		}
	});

	window.ProjectWikiPermissionsModal = { open };
})();
