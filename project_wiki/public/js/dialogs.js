(function () {
	'use strict';

	let stylesInjected = false;

	function ensureDialogStyles() {
		if (stylesInjected) return;
		stylesInjected = true;
		const style = document.createElement('style');
		style.textContent = `
			.pw-ui-overlay {
				position: fixed;
				inset: 0;
				background: rgba(15, 23, 42, 0.52);
				backdrop-filter: blur(2px);
				display: flex;
				align-items: center;
				justify-content: center;
				padding: 16px;
				z-index: 1200;
			}
			.pw-ui-card {
				width: 460px;
				max-width: 100%;
				background: #ffffff;
				border-radius: 12px;
				border: 1px solid #e2e8f0;
				box-shadow: 0 24px 48px rgba(15, 23, 42, 0.22);
				overflow: hidden;
				font-family: inherit;
			}
			.pw-ui-head {
				display: flex;
				justify-content: space-between;
				align-items: flex-start;
				gap: 12px;
				padding: 18px 20px 12px;
				border-bottom: 1px solid #f1f5f9;
			}
			.pw-ui-head h3 {
				margin: 0;
				font-size: 1.08rem;
				font-weight: 700;
				color: #0f172a;
			}
			.pw-ui-sub {
				margin: 4px 0 0;
				font-size: 12.5px;
				color: #64748b;
				line-height: 1.45;
			}
			.pw-ui-close {
				border: none;
				background: transparent;
				color: #64748b;
				font-size: 18px;
				line-height: 1;
				cursor: pointer;
				padding: 2px 6px;
				border-radius: 6px;
			}
			.pw-ui-close:hover {
				background: #f1f5f9;
				color: #0f172a;
			}
			.pw-ui-body {
				padding: 16px 20px;
				display: flex;
				flex-direction: column;
				gap: 14px;
			}
			.pw-ui-field label {
				display: block;
				font-size: 12.5px;
				font-weight: 600;
				color: #1e293b;
				margin-bottom: 6px;
			}
			.pw-ui-field .form-control {
				border-radius: 8px;
				border: 1px solid #cbd5e1;
				font-size: 13.5px;
				box-shadow: none;
			}
			.pw-ui-field .form-control:focus {
				border-color: #2563eb;
				box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.12);
				outline: none;
			}
			.pw-ui-row-2 {
				display: grid;
				grid-template-columns: 1fr 1fr;
				gap: 12px;
			}
			.pw-ui-radio-group {
				display: flex;
				flex-direction: column;
				gap: 8px;
			}
			.pw-ui-radio-opt {
				display: flex;
				align-items: flex-start;
				gap: 9px;
				padding: 9px 11px;
				border: 1px solid #e2e8f0;
				border-radius: 8px;
				background: #f8fafc;
				cursor: pointer;
				font-weight: 400;
				margin: 0;
			}
			.pw-ui-radio-opt:hover {
				border-color: #93c5fd;
				background: #eff6ff;
			}
			.pw-ui-radio-opt input {
				margin-top: 3px;
			}
			.pw-ui-radio-title {
				font-size: 13px;
				font-weight: 600;
				color: #0f172a;
			}
			.pw-ui-radio-desc {
				font-size: 11.5px;
				color: #64748b;
			}
			.pw-ui-err {
				display: none;
				padding: 8px 10px;
				border-radius: 8px;
				background: #fef2f2;
				border: 1px solid #fecaca;
				color: #b91c1c;
				font-size: 12.5px;
			}
			.pw-ui-msg {
				margin: 0;
				font-size: 13.5px;
				color: #334155;
				line-height: 1.55;
			}
			.pw-ui-foot {
				display: flex;
				justify-content: flex-end;
				gap: 8px;
				padding: 12px 20px 16px;
				background: #f8fafc;
				border-top: 1px solid #f1f5f9;
			}
			.pw-error-card {
				max-width: 560px;
				margin: 48px auto;
				padding: 32px 28px;
				border: 1px solid #e2e8f0;
				border-radius: 12px;
				background: #ffffff;
				text-align: center;
				box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
			}
			.pw-error-card h2 {
				margin: 0 0 8px;
				font-size: 1.25rem;
				font-weight: 700;
				color: #0f172a;
			}
			.pw-error-card p {
				margin: 0 0 20px;
				color: #475569;
				font-size: 14px;
				line-height: 1.55;
			}
		`;
		document.head.appendChild(style);
	}

	function escapeHtml(str) {
		return String(str || '')
			.replace(/&/g, '&amp;')
			.replace(/</g, '&lt;')
			.replace(/>/g, '&gt;')
			.replace(/"/g, '&quot;');
	}

	function stripHtml(str) {
		const div = document.createElement('div');
		div.innerHTML = String(str || '');
		return (div.textContent || div.innerText || '').trim();
	}

	function looksLikeInternalTrace(text) {
		const val = String(text || '');
		return (
			/Traceback\s*\(most recent call last\)/i.test(val) ||
			/File\s+["'][^"']+\.py["']/.test(val) ||
			/frappe\.exceptions\./.test(val) ||
			/pymysql\.err\./.test(val)
		);
	}

	function extractErrorMessage(resp, fallback) {
		const defaultMsg = fallback || 'Something went wrong. Please try again.';
		if (!resp) return defaultMsg;

		const status = resp.status || (resp.xhr && resp.xhr.status) || 0;
		const serverMsgsRaw = resp._server_messages || (resp.responseJSON && resp.responseJSON._server_messages);
		if (serverMsgsRaw) {
			try {
				const arr = typeof serverMsgsRaw === 'string' ? JSON.parse(serverMsgsRaw) : serverMsgsRaw;
				if (Array.isArray(arr) && arr.length) {
					const parsed = typeof arr[0] === 'string' ? JSON.parse(arr[0]) : arr[0];
					const clean = stripHtml(parsed && parsed.message ? parsed.message : '');
					if (clean && !looksLikeInternalTrace(clean)) {
						return clean;
					}
				}
			} catch (e) { /* ignore malformed server messages */ }
		}

		if (status === 401) return 'Please sign in to continue.';
		if (status === 403) return 'You do not have permission to access this resource.';
		if (status === 404) return 'The requested item could not be found.';
		if (status === 423) return 'This document is currently locked for editing by another user.';
		if (status === 409) return 'This document was updated elsewhere. Please reload before saving.';
		if (status === 429) return 'Too many requests. Please wait a moment and try again.';
		if (status >= 500) {
			reportClientError('api_5xx', defaultMsg, { status });
			return defaultMsg;
		}
		return defaultMsg;
	}

	let lastReportedAt = 0;
	function reportClientError(source, description, context) {
		try {
			const now = Date.now();
			if (now - lastReportedAt < 3000) return;
			lastReportedAt = now;
			const uid = window.frappe?.session?.user;
			if (!uid || uid === 'Guest') return;
			if (!window.frappe || typeof frappe.call !== 'function') return;
			frappe.call({
				method: 'project_wiki.security.log_client_error',
				args: {
					source: String(source || 'frontend').slice(0, 80),
					description: String(description || 'Unexpected UI error').slice(0, 300),
					context: JSON.stringify(Object.assign({ page: window.location.pathname }, context || {})),
				},
				quiet: true,
			});
		} catch (e) { /* never loop on error reporting */ }
	}

	window.addEventListener('error', (event) => {
		if (!window.location.pathname.startsWith('/project-wiki')) return;
		reportClientError('window.onerror', event.message || 'Uncaught JS error', {
			file: event.filename ? String(event.filename).split('/').pop() : '',
			line: event.lineno || 0,
		});
	});

	window.addEventListener('unhandledrejection', (event) => {
		if (!window.location.pathname.startsWith('/project-wiki')) return;
		const reason = event && event.reason ? (event.reason.message || String(event.reason)) : 'Unhandled rejection';
		reportClientError('window.unhandledrejection', reason, {});
	});

	function showAlert(message, indicator) {
		const clean = looksLikeInternalTrace(message)
			? 'An unexpected error occurred. Please try again.'
			: String(message || '');
		if (window.frappe && typeof frappe.show_alert === 'function') {
			frappe.show_alert({ message: escapeHtml(clean), indicator: indicator || 'blue' });
		}
	}

	function renderFieldHtml(f) {
		const id = `pw-f-${escapeHtml(f.name)}`;
		const labelHtml = f.label
			? `<label for="${id}">${escapeHtml(f.label)}${f.required ? ' <span style="color:#dc2626;">*</span>' : ''}</label>`
			: '';

		if (f.type === 'textarea') {
			return `<div class="pw-ui-field">${labelHtml}<textarea id="${id}" name="${escapeHtml(f.name)}" class="form-control" rows="${Number(f.rows || 3)}" placeholder="${escapeHtml(f.placeholder || '')}">${escapeHtml(f.value || '')}</textarea></div>`;
		}
		if (f.type === 'select') {
			const opts = (f.options || []).map((o) => {
				const val = typeof o === 'object' ? o.value : o;
				const lbl = typeof o === 'object' ? o.label : o;
				const sel = String(val) === String(f.value ?? '') ? 'selected' : '';
				return `<option value="${escapeHtml(val)}" ${sel}>${escapeHtml(lbl)}</option>`;
			}).join('');
			return `<div class="pw-ui-field">${labelHtml}<select id="${id}" name="${escapeHtml(f.name)}" class="form-control">${opts}</select></div>`;
		}
		if (f.type === 'radio') {
			const opts = (f.options || []).map((o) => {
				const checked = String(o.value) === String(f.value ?? '') ? 'checked' : '';
				return `
					<label class="pw-ui-radio-opt">
						<input type="radio" name="${escapeHtml(f.name)}" value="${escapeHtml(o.value)}" ${checked} />
						<div>
							<div class="pw-ui-radio-title">${escapeHtml(o.label)}</div>
							${o.description ? `<div class="pw-ui-radio-desc">${escapeHtml(o.description)}</div>` : ''}
						</div>
					</label>
				`;
			}).join('');
			return `<div class="pw-ui-field">${labelHtml}<div class="pw-ui-radio-group">${opts}</div></div>`;
		}
		if (f.type === 'number') {
			return `<div class="pw-ui-field">${labelHtml}<input id="${id}" name="${escapeHtml(f.name)}" type="number" min="${Number(f.min ?? 1)}" max="${Number(f.max ?? 100)}" class="form-control" value="${escapeHtml(f.value ?? '')}" placeholder="${escapeHtml(f.placeholder || '')}" /></div>`;
		}
		return `<div class="pw-ui-field">${labelHtml}<input id="${id}" name="${escapeHtml(f.name)}" type="text" class="form-control" value="${escapeHtml(f.value || '')}" placeholder="${escapeHtml(f.placeholder || '')}" /></div>`;
	}

	function openFormModal(options) {
		ensureDialogStyles();
		const opts = options || {};
		const overlay = document.createElement('div');
		overlay.className = 'pw-ui-overlay';

		const fields = opts.fields || [];
		const fieldsMarkup = opts.inlinePair && fields.length === 2
			? `<div class="pw-ui-row-2">${renderFieldHtml(fields[0])}${renderFieldHtml(fields[1])}</div>`
			: fields.map(renderFieldHtml).join('');

		const btnClass = opts.danger ? 'btn btn-danger btn-sm' : 'btn btn-primary btn-sm';
		overlay.innerHTML = `
			<div class="pw-ui-card" role="dialog" aria-modal="true">
				<div class="pw-ui-head">
					<div>
						<h3>${escapeHtml(opts.title || 'Dialog')}</h3>
						${opts.subtitle ? `<p class="pw-ui-sub">${escapeHtml(opts.subtitle)}</p>` : ''}
					</div>
					<button type="button" class="pw-ui-close" aria-label="Close">✕</button>
				</div>
				<form class="pw-ui-form" novalidate>
					<div class="pw-ui-body">
						${opts.message ? `<p class="pw-ui-msg">${escapeHtml(opts.message)}</p>` : ''}
						${fieldsMarkup}
						<div class="pw-ui-err"></div>
					</div>
					<div class="pw-ui-foot">
						${opts.extraAction ? `<button type="button" class="btn btn-default btn-sm pw-ui-extra" style="margin-right:auto;">${escapeHtml(opts.extraAction.label)}</button>` : ''}
						<button type="button" class="btn btn-default btn-sm pw-ui-cancel">${escapeHtml(opts.cancelLabel || 'Cancel')}</button>
						<button type="submit" class="${btnClass} pw-ui-submit">${escapeHtml(opts.submitLabel || 'Save')}</button>
					</div>
				</form>
			</div>
		`;
		document.body.appendChild(overlay);

		const form = overlay.querySelector('.pw-ui-form');
		const errEl = overlay.querySelector('.pw-ui-err');
		const submitBtn = overlay.querySelector('.pw-ui-submit');

		function close() {
			document.removeEventListener('keydown', onEsc);
			overlay.remove();
		}

		function onEsc(e) {
			if (e.key === 'Escape') close();
		}
		document.addEventListener('keydown', onEsc);

		overlay.addEventListener('click', (e) => {
			if (e.target === overlay) close();
		});
		overlay.querySelector('.pw-ui-close').addEventListener('click', close);
		overlay.querySelector('.pw-ui-cancel').addEventListener('click', () => {
			close();
			if (typeof opts.onCancel === 'function') opts.onCancel();
		});

		const extraBtn = overlay.querySelector('.pw-ui-extra');
		if (extraBtn && opts.extraAction) {
			extraBtn.addEventListener('click', () => {
				close();
				opts.extraAction.onClick();
			});
		}

		function showError(msg) {
			errEl.textContent = msg;
			errEl.style.display = 'block';
		}

		function readValues() {
			const values = {};
			for (const f of fields) {
				if (f.type === 'radio') {
					const checked = form.querySelector(`input[name="${CSS.escape(f.name)}"]:checked`);
					values[f.name] = checked ? checked.value : '';
				} else {
					const el = form.querySelector(`[name="${CSS.escape(f.name)}"]`);
					values[f.name] = el ? el.value : '';
				}
			}
			return values;
		}

		form.addEventListener('submit', (e) => {
			e.preventDefault();
			errEl.style.display = 'none';
			const values = readValues();
			for (const f of fields) {
				const raw = String(values[f.name] ?? '').trim();
				if (f.required && !raw) {
					showError(`${f.label || f.name} is required.`);
					const inputEl = form.querySelector(`[name="${CSS.escape(f.name)}"]`);
					if (inputEl && inputEl.focus) inputEl.focus();
					return;
				}
				if (typeof f.validate === 'function') {
					const customErr = f.validate(values[f.name], values);
					if (customErr) {
						showError(customErr);
						return;
					}
				}
			}
			if (typeof opts.onSubmit === 'function') {
				opts.onSubmit(values, {
					close,
					showError,
					setBusy: (busy, label) => {
						submitBtn.disabled = Boolean(busy);
						submitBtn.textContent = busy && label ? label : (opts.submitLabel || 'Save');
					},
				});
			} else {
				close();
			}
		});

		const firstInput = form.querySelector('input[type="text"], input[type="number"], textarea, select');
		if (firstInput && firstInput.focus) {
			setTimeout(() => {
				firstInput.focus();
				if (typeof firstInput.select === 'function' && firstInput.type === 'text') {
					firstInput.select();
				}
			}, 15);
		}
		return { close };
	}

	function confirmAction(options) {
		const opts = options || {};
		return openFormModal({
			title: opts.title || 'Confirm Action',
			subtitle: opts.subtitle || '',
			message: opts.message || 'Are you sure you want to continue?',
			submitLabel: opts.confirmLabel || 'Confirm',
			cancelLabel: opts.cancelLabel || 'Cancel',
			danger: Boolean(opts.danger),
			onSubmit: (_vals, ctx) => {
				ctx.close();
				if (typeof opts.onConfirm === 'function') opts.onConfirm();
			},
		});
	}

	function renderErrorCard(containerOrSelector, options) {
		ensureDialogStyles();
		const el = typeof containerOrSelector === 'string'
			? document.querySelector(containerOrSelector)
			: containerOrSelector;
		if (!el) return;
		const opts = options || {};
		const title = escapeHtml(opts.title || 'Unable to Load');
		const msg = escapeHtml(opts.message || 'The requested resource could not be loaded.');
		const backUrl = escapeHtml(opts.backUrl || '/project-wiki');
		const backLabel = escapeHtml(opts.backLabel || '← Back to Workspace');
		el.innerHTML = `
			<div class="pw-error-card">
				<h2>${title}</h2>
				<p>${msg}</p>
				<a href="${backUrl}" class="btn btn-primary btn-sm">${backLabel}</a>
			</div>
		`;
	}

	window.ProjectWikiUI = {
		openModal: openFormModal,
		confirm: confirmAction,
		showAlert,
		extractErrorMessage,
		renderErrorCard,
	};
})();
