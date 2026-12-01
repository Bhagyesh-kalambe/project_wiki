import { Editor, Extension, Node, mergeAttributes } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import Underline from '@tiptap/extension-underline';
import TextStyle from '@tiptap/extension-text-style';
import Color from '@tiptap/extension-color';
import FontFamily from '@tiptap/extension-font-family';
import Highlight from '@tiptap/extension-highlight';
import Subscript from '@tiptap/extension-subscript';
import Superscript from '@tiptap/extension-superscript';
import TextAlign from '@tiptap/extension-text-align';
import TaskList from '@tiptap/extension-task-list';
import TaskItem from '@tiptap/extension-task-item';
import Link from '@tiptap/extension-link';
import Image from '@tiptap/extension-image';
import Table from '@tiptap/extension-table';
import TableRow from '@tiptap/extension-table-row';
import TableHeader from '@tiptap/extension-table-header';
import TableCell from '@tiptap/extension-table-cell';
import CharacterCount from '@tiptap/extension-character-count';
import Placeholder from '@tiptap/extension-placeholder';
import Typography from '@tiptap/extension-typography';
import { Plugin, PluginKey } from '@tiptap/pm/state';
import { Decoration, DecorationSet } from '@tiptap/pm/view';

// ---------------------------------------------------------------------------
// Custom Tiptap Extensions for full Microsoft Word parity
// ---------------------------------------------------------------------------

const FontSize = Extension.create({
	name: 'fontSize',
	addOptions() {
		return { types: ['textStyle'] };
	},
	addGlobalAttributes() {
		return [
			{
				types: this.options.types,
				attributes: {
					fontSize: {
						default: null,
						parseHTML: (el) => el.style.fontSize || null,
						renderHTML: (attrs) => (attrs.fontSize ? { style: `font-size: ${attrs.fontSize}` } : {}),
					},
				},
			},
		];
	},
	addCommands() {
		return {
			setFontSize:
				(fontSize) =>
					({ chain }) =>
						chain().setMark('textStyle', { fontSize }).run(),
			unsetFontSize:
				() =>
					({ chain }) =>
						chain().setMark('textStyle', { fontSize: null }).removeEmptyTextStyle().run(),
		};
	},
});

const LineHeight = Extension.create({
	name: 'lineHeight',
	addOptions() {
		return { types: ['paragraph', 'heading'] };
	},
	addGlobalAttributes() {
		return [
			{
				types: this.options.types,
				attributes: {
					lineHeight: {
						default: null,
						parseHTML: (el) => el.style.lineHeight || null,
						renderHTML: (attrs) => (attrs.lineHeight ? { style: `line-height: ${attrs.lineHeight}` } : {}),
					},
				},
			},
		];
	},
	addCommands() {
		return {
			setLineHeight:
				(lineHeight) =>
					({ commands }) =>
						this.options.types.every((type) => commands.updateAttributes(type, { lineHeight })),
			unsetLineHeight:
				() =>
					({ commands }) =>
						this.options.types.every((type) => commands.resetAttributes(type, 'lineHeight')),
		};
	},
});

const Indent = Extension.create({
	name: 'indent',
	addOptions() {
		return {
			types: ['paragraph', 'heading', 'blockquote'],
			minLevel: 0,
			maxLevel: 8,
			stepPx: 32,
		};
	},
	addGlobalAttributes() {
		return [
			{
				types: this.options.types,
				attributes: {
					indent: {
						default: 0,
						parseHTML: (el) => {
							const ml = parseInt(el.style.marginLeft || '0', 10);
							return Number.isFinite(ml) && ml > 0 ? Math.round(ml / 32) : 0;
						},
						renderHTML: (attrs) =>
							attrs.indent > 0 ? { style: `margin-left: ${attrs.indent * 32}px` } : {},
					},
				},
			},
		];
	},
	addCommands() {
		const updateIndent =
			(delta) =>
				({ tr, state, dispatch }) => {
					const { selection } = state;
					let modified = false;
					state.doc.nodesBetween(selection.from, selection.to, (node, pos) => {
						if (this.options.types.includes(node.type.name)) {
							const cur = node.attrs.indent || 0;
							const next = Math.max(this.options.minLevel, Math.min(this.options.maxLevel, cur + delta));
							if (next !== cur) {
								tr.setNodeMarkup(pos, undefined, { ...node.attrs, indent: next });
								modified = true;
							}
						}
					});
					if (modified && dispatch) dispatch(tr);
					return modified;
				};
		return {
			increaseIndent: () => updateIndent(1),
			decreaseIndent: () => updateIndent(-1),
		};
	},
	addKeyboardShortcuts() {
		return {
			Tab: () => {
				if (this.editor.isActive('bulletList') || this.editor.isActive('orderedList')) {
					return this.editor.commands.sinkListItem('listItem');
				}
				if (this.editor.isActive('taskList')) {
					return this.editor.commands.sinkListItem('taskItem');
				}
				if (this.editor.isActive('table')) {
					return false;
				}
				return this.editor.commands.increaseIndent();
			},
			'Shift-Tab': () => {
				if (this.editor.isActive('bulletList') || this.editor.isActive('orderedList')) {
					return this.editor.commands.liftListItem('listItem');
				}
				if (this.editor.isActive('taskList')) {
					return this.editor.commands.liftListItem('taskItem');
				}
				if (this.editor.isActive('table')) {
					return false;
				}
				return this.editor.commands.decreaseIndent();
			},
		};
	},
});

const PageBreak = Node.create({
	name: 'pageBreak',
	group: 'block',
	atom: true,
	selectable: true,
	parseHTML() {
		return [{ tag: 'div[data-page-break="true"]' }];
	},
	renderHTML() {
		return ['div', { 'data-page-break': 'true', class: 'pw-page-break' }, ['span', 'Page Break']];
	},
	addCommands() {
		return {
			insertPageBreak:
				() =>
					({ chain }) =>
						chain().insertContent({ type: this.name }).run(),
		};
	},
});

const Callout = Node.create({
	name: 'callout',
	group: 'block',
	content: 'block+',
	defining: true,
	addAttributes() {
		return {
			variant: {
				default: 'info',
				parseHTML: (el) => el.getAttribute('data-variant') || 'info',
				renderHTML: (attrs) => ({ 'data-variant': attrs.variant }),
			},
		};
	},
	parseHTML() {
		return [{ tag: 'div[data-callout="true"]' }];
	},
	renderHTML({ HTMLAttributes }) {
		return ['div', mergeAttributes(HTMLAttributes, { 'data-callout': 'true', class: `pw-callout pw-callout-${HTMLAttributes['data-variant'] || 'info'}` }), 0];
	},
	addCommands() {
		return {
			setCallout:
				(variant = 'info') =>
					({ commands }) =>
						commands.insertContent({
							type: this.name,
							attrs: { variant },
							content: [{ type: 'paragraph' }],
						}),
		};
	},
});

const ResizableImage = Image.extend({
	addAttributes() {
		return {
			...this.parent?.(),
			width: {
				default: '100%',
				parseHTML: (el) => el.getAttribute('width') || el.style.width || '100%',
				renderHTML: (attrs) => (attrs.width ? { style: `width: ${attrs.width}` } : {}),
			},
			align: {
				default: 'left',
				parseHTML: (el) => el.getAttribute('data-align') || 'left',
				renderHTML: (attrs) => ({ 'data-align': attrs.align, class: `pw-img-align-${attrs.align || 'left'}` }),
			},
		};
	},
});

const StyledTableCell = TableCell.extend({
	addAttributes() {
		return {
			...this.parent?.(),
			backgroundColor: {
				default: null,
				parseHTML: (el) => el.style.backgroundColor || null,
				renderHTML: (attrs) => (attrs.backgroundColor ? { style: `background-color: ${attrs.backgroundColor}` } : {}),
			},
		};
	},
});

const StyledTableHeader = TableHeader.extend({
	addAttributes() {
		return {
			...this.parent?.(),
			backgroundColor: {
				default: null,
				parseHTML: (el) => el.style.backgroundColor || null,
				renderHTML: (attrs) => (attrs.backgroundColor ? { style: `background-color: ${attrs.backgroundColor}` } : {}),
			},
		};
	},
});

const mentionPluginKey = new PluginKey('pwMentionSuggestion');

const MentionNode = Node.create({
	name: 'mention',
	group: 'inline',
	inline: true,
	atom: true,
	selectable: false,
	addAttributes() {
		return {
			user: {
				default: '',
				parseHTML: (el) => el.getAttribute('data-user') || '',
				renderHTML: (attrs) => ({ 'data-user': attrs.user || '' }),
			},
			label: {
				default: '',
				parseHTML: (el) => (el.textContent || '').replace(/^@/, '').trim(),
				renderHTML: () => ({}),
			},
		};
	},
	parseHTML() {
		return [{ tag: 'span[data-mention="true"]' }];
	},
	renderHTML({ node, HTMLAttributes }) {
		const label = node.attrs.label || node.attrs.user || 'user';
		return [
			'span',
			mergeAttributes(HTMLAttributes, { 'data-mention': 'true', class: 'pw-mention' }),
			`@${label}`,
		];
	},
});

function createMentionSuggestion(getMentionUsers) {
	return Extension.create({
		name: 'mentionSuggestion',
		addProseMirrorPlugins() {
			let popupEl = null;
			let items = [];
			let selectedIdx = 0;
			let activeRange = null;
			let lastQuery = '';

			const closePopup = () => {
				if (popupEl) {
					popupEl.remove();
					popupEl = null;
				}
				items = [];
				selectedIdx = 0;
				activeRange = null;
				lastQuery = '';
			};

			const insertItem = (view, item) => {
				if (!activeRange || !item) return;
				const { from, to } = activeRange;
				const mentionType = view.state.schema.nodes.mention;
				if (!mentionType) return;
				const node = mentionType.create({ user: item.user, label: item.full_name || item.user });
				const tr = view.state.tr.replaceWith(from, to, [node, view.state.schema.text(' ')]);
				view.dispatch(tr);
				view.focus();
				closePopup();
			};

			const renderPopup = (view, query, range) => {
				lastQuery = query;
				const list = (getMentionUsers ? getMentionUsers(query) : []) || [];
				items = list;
				activeRange = range;
				if (!items.length) {
					closePopup();
					return;
				}
				if (selectedIdx >= items.length) selectedIdx = 0;
				const prevScrollTop = popupEl ? popupEl.scrollTop : 0;
				if (!popupEl) {
					popupEl = document.createElement('div');
					popupEl.className = 'pw-mention-popup';
					document.body.appendChild(popupEl);
				}
				let coords = view.coordsAtPos(range.from);
				const scroller = view.dom.closest('.pw-canvas-scroller');
				if (scroller && window.innerHeight - (coords.bottom + 4) < 120) {
					scroller.scrollTop += 140 - (window.innerHeight - coords.bottom);
					coords = view.coordsAtPos(range.from);
				}
				const left = Math.max(8, Math.min(coords.left, window.innerWidth - 282));
				const top = Math.max(8, Math.min(coords.bottom + 4, window.innerHeight - 92));
				const maxH = Math.max(88, Math.min(205, window.innerHeight - top - 12));
				popupEl.style.left = `${left}px`;
				popupEl.style.top = `${top}px`;
				popupEl.style.maxHeight = `${maxH}px`;

				popupEl.innerHTML = items
					.map(
						(m, idx) => `
					<button type="button" class="pw-mention-item ${idx === selectedIdx ? 'active' : ''}" data-idx="${idx}">
						<span class="pw-mention-name">@${escapeHtml(m.full_name || m.user)}</span>
						<span class="pw-mention-meta">${escapeHtml(m.role || m.user)}</span>
					</button>
				`
					)
					.join('');
				popupEl.scrollTop = prevScrollTop;
				const activeBtn = popupEl.querySelector('.pw-mention-item.active');
				if (activeBtn) activeBtn.scrollIntoView({ block: 'nearest' });
				popupEl.querySelectorAll('.pw-mention-item').forEach((btn) => {
					btn.addEventListener('mousedown', (e) => {
						e.preventDefault();
						const idx = Number(btn.dataset.idx);
						insertItem(view, items[idx]);
					});
				});
			};

			return [
				new Plugin({
					key: mentionPluginKey,
					view() {
						return {
							update(view) {
								if (!view.editable || !getMentionUsers) {
									closePopup();
									return;
								}
								const { selection } = view.state;
								if (!selection.empty) {
									closePopup();
									return;
								}
								const $from = selection.$from;
								const blockStart = $from.start();
								const textBefore = view.state.doc.textBetween(blockStart, $from.pos, '\n', '\0');
								const match = textBefore.match(/(?:^|\s)@([A-Za-z0-9._\s-]{0,28})$/);
								if (!match) {
									closePopup();
									return;
								}
								const query = match[1];
								const atOffset = match[0].indexOf('@');
								const matchStartInBlock = textBefore.length - match[0].length + atOffset;
								const from = blockStart + matchStartInBlock;
								const to = $from.pos;
								renderPopup(view, query, { from, to });
							},
							destroy() {
								closePopup();
							},
						};
					},
					props: {
						handleKeyDown(view, event) {
							if (!popupEl || !items.length) return false;
							if (event.key === 'ArrowDown') {
								event.preventDefault();
								selectedIdx = (selectedIdx + 1) % items.length;
								renderPopup(view, lastQuery, activeRange);
								return true;
							}
							if (event.key === 'ArrowUp') {
								event.preventDefault();
								selectedIdx = (selectedIdx - 1 + items.length) % items.length;
								renderPopup(view, lastQuery, activeRange);
								return true;
							}
							if (event.key === 'Enter' || event.key === 'Tab') {
								event.preventDefault();
								insertItem(view, items[selectedIdx]);
								return true;
							}
							if (event.key === 'Escape') {
								event.preventDefault();
								closePopup();
								return true;
							}
							return false;
						},
					},
				}),
			];
		},
	});
}

const searchPluginKey = new PluginKey('pwSearchAndReplace');

const SearchAndReplace = Extension.create({
	name: 'searchAndReplace',
	addStorage() {
		return {
			searchTerm: '',
			replaceTerm: '',
			caseSensitive: false,
			results: [],
			currentIndex: 0,
		};
	},
	addProseMirrorPlugins() {
		const ext = this;
		const computeMatches = (doc, term, caseSensitive) => {
			const matches = [];
			if (!term) return matches;
			const needle = caseSensitive ? term : term.toLowerCase();
			doc.descendants((node, pos) => {
				if (!node.isText) return;
				const hay = caseSensitive ? node.text : node.text.toLowerCase();
				let idx = 0;
				while ((idx = hay.indexOf(needle, idx)) !== -1) {
					matches.push({ from: pos + idx, to: pos + idx + term.length });
					idx += Math.max(1, term.length);
				}
			});
			return matches;
		};

		return [
			new Plugin({
				key: searchPluginKey,
				state: {
					init: () => DecorationSet.empty,
					apply(tr, old, oldState, newState) {
						const term = ext.storage.searchTerm;
						if (!term) {
							ext.storage.results = [];
							ext.storage.currentIndex = 0;
							return DecorationSet.empty;
						}
						const matches = computeMatches(newState.doc, term, ext.storage.caseSensitive);
						ext.storage.results = matches;
						if (ext.storage.currentIndex >= matches.length) {
							ext.storage.currentIndex = Math.max(0, matches.length - 1);
						}
						const decos = matches.map((m, i) =>
							Decoration.inline(m.from, m.to, {
								class: i === ext.storage.currentIndex ? 'pw-search-match pw-search-current' : 'pw-search-match',
							})
						);
						return DecorationSet.create(newState.doc, decos);
					},
				},
				props: {
					decorations(state) {
						return this.getState(state);
					},
				},
			}),
		];
	},
});

// ---------------------------------------------------------------------------
// Editor Controller & Word-Like UI
// ---------------------------------------------------------------------------

const SYMBOLS = ['©', '®', '™', '§', '¶', '•', '→', '←', '↑', '↓', '±', '×', '÷', '≤', '≥', '≠', '≈', '∞', '°', '€', '£', '₹', '✓', '✗', '★', '☆'];

function escapeHtml(str) {
	return String(str || '')
		.replace(/&/g, '&amp;')
		.replace(/</g, '&lt;')
		.replace(/>/g, '&gt;')
		.replace(/"/g, '&quot;');
}

const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const ALLOWED_IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];

function isSafeUrl(url) {
	const val = String(url || '').trim();
	if (!val) return false;
	return /^(https?:\/\/|\/private\/files\/|\/files\/|\/assets\/|mailto:|#)/i.test(val);
}

function uploadImageFile(file, documentName) {
	return new Promise((resolve, reject) => {
		if (!file) return reject(new Error('No file selected'));
		if (file.size > MAX_IMAGE_BYTES) {
			return reject(new Error('Image exceeds maximum 10 MB size limit.'));
		}
		if (file.type && !ALLOWED_IMAGE_TYPES.includes(file.type.toLowerCase())) {
			return reject(new Error('Only PNG, JPG, GIF, and WEBP images are supported.'));
		}

		const formData = new FormData();
		formData.append('file', file, file.name || 'image.png');
		if (documentName) {
			formData.append('document', documentName);
		}

		const headers = {};
		if (window.frappe && frappe.csrf_token) {
			headers['X-Frappe-CSRF-Token'] = frappe.csrf_token;
		}
		fetch('/api/method/project_wiki.api.documents.upload_image', {
			method: 'POST',
			headers,
			body: formData,
			credentials: 'same-origin',
		})
			.then((res) => res.json().then((data) => ({ ok: res.ok, status: res.status, data })))
			.then(({ ok, status, data }) => {
				if (ok && data && data.message && data.message.file_url) {
					resolve(data.message.file_url);
				} else {
					const msg = window.ProjectWikiUI
						? window.ProjectWikiUI.extractErrorMessage({ status, responseJSON: data }, 'Image upload failed. Please check the file type and size.')
						: 'Image upload failed. Please check the file type and size.';
					reject(new Error(msg));
				}
			})
			.catch(() => reject(new Error('Image upload failed. Please check your connection and try again.')));
	});
}

function buildToolbarHTML() {
	return `
	<div class="pw-ribbon">
		<div class="pw-ribbon-tabs">
			<button type="button" class="pw-ribbon-tab active" data-tab="home">Home</button>
			<button type="button" class="pw-ribbon-tab" data-tab="insert">Insert</button>
			<button type="button" class="pw-ribbon-tab" data-tab="table">Table</button>
			<button type="button" class="pw-ribbon-tab" data-tab="layout">Layout &amp; Export</button>
			<span class="pw-ribbon-spacer"></span>
			<button type="button" class="pw-ribbon-quick" data-action="toggleOutline" title="Document Outline">Outline</button>
			<button type="button" class="pw-ribbon-quick" data-action="toggleFindReplace" title="Find &amp; Replace (Ctrl+H)">Find</button>
			<button type="button" class="pw-ribbon-quick" data-action="togglePageMode" title="Toggle A4 Word Page View">Page View</button>
		</div>

		<!-- HOME TAB -->
		<div class="pw-toolbar-panel active" data-panel="home">
			<div class="pw-tg">
				<button type="button" data-cmd="undo" title="Undo (Ctrl+Z)">Undo</button>
				<button type="button" data-cmd="redo" title="Redo (Ctrl+Y)">Redo</button>
				<button type="button" data-cmd="formatPainter" title="Format Painter">Painter</button>
				<button type="button" data-cmd="clearFormat" title="Clear Formatting">Clear</button>
			</div>

			<div class="pw-tg">
				<select data-select="heading" title="Paragraph Style">
					<option value="p">Normal</option>
					<option value="h1">Heading 1</option>
					<option value="h2">Heading 2</option>
					<option value="h3">Heading 3</option>
					<option value="h4">Heading 4</option>
					<option value="h5">Heading 5</option>
					<option value="h6">Heading 6</option>
				</select>
				<select data-select="fontFamily" title="Font Family">
					<option value="">Font Family</option>
					<option value="Inter, sans-serif">Inter</option>
					<option value="Calibri, sans-serif">Calibri</option>
					<option value="Arial, sans-serif">Arial</option>
					<option value="Georgia, serif">Georgia</option>
					<option value="Times New Roman, serif">Times New Roman</option>
					<option value="Cambria, serif">Cambria</option>
					<option value="Verdana, sans-serif">Verdana</option>
					<option value="Trebuchet MS, sans-serif">Trebuchet MS</option>
					<option value="Courier New, monospace">Courier New</option>
				</select>
				<select data-select="fontSize" title="Font Size">
					<option value="">Size</option>
					<option value="11px">8</option>
					<option value="12px">9</option>
					<option value="13px">10</option>
					<option value="15px">11</option>
					<option value="16px">12</option>
					<option value="18px">14</option>
					<option value="21px">16</option>
					<option value="24px">18</option>
					<option value="28px">21</option>
					<option value="32px">24</option>
					<option value="38px">28</option>
					<option value="48px">36</option>
					<option value="64px">48</option>
				</select>
			</div>

			<div class="pw-tg">
				<button type="button" data-cmd="bold" title="Bold (Ctrl+B)"><b>B</b></button>
				<button type="button" data-cmd="italic" title="Italic (Ctrl+I)"><i>I</i></button>
				<button type="button" data-cmd="underline" title="Underline (Ctrl+U)"><u>U</u></button>
				<button type="button" data-cmd="strike" title="Strikethrough"><s>S</s></button>
				<button type="button" data-cmd="subscript" title="Subscript">X<sub>2</sub></button>
				<button type="button" data-cmd="superscript" title="Superscript">X<sup>2</sup></button>
				<button type="button" data-cmd="code" title="Inline Code">&lt;/&gt;</button>
			</div>

			<div class="pw-tg">
				<label class="pw-color-wrap" title="Font Color">
					<span>A</span>
					<input type="color" data-color="text" value="#111827" />
				</label>
				<label class="pw-color-wrap pw-hl-wrap" title="Highlight Color">
					<span>HL</span>
					<input type="color" data-color="highlight" value="#fef08a" />
				</label>
				<button type="button" data-cmd="unsetHighlight" title="Remove Highlight">No HL</button>
			</div>

			<div class="pw-tg">
				<button type="button" data-cmd="alignLeft" title="Align Left">Left</button>
				<button type="button" data-cmd="alignCenter" title="Center">Center</button>
				<button type="button" data-cmd="alignRight" title="Align Right">Right</button>
				<button type="button" data-cmd="alignJustify" title="Justify">Justify</button>
				<select data-select="lineHeight" title="Line Spacing">
					<option value="">Spacing</option>
					<option value="1.0">1.0</option>
					<option value="1.15">1.15</option>
					<option value="1.5">1.5</option>
					<option value="2.0">2.0</option>
					<option value="2.5">2.5</option>
				</select>
			</div>

			<div class="pw-tg">
				<button type="button" data-cmd="bulletList" title="Bullet List">Bullets</button>
				<button type="button" data-cmd="orderedList" title="Numbered List">1. List</button>
				<button type="button" data-cmd="taskList" title="Checklist">Tasks</button>
				<button type="button" data-cmd="outdent" title="Decrease Indent (Shift+Tab)">Outdent</button>
				<button type="button" data-cmd="indent" title="Increase Indent (Tab)">Indent</button>
			</div>
		</div>

		<!-- INSERT TAB -->
		<div class="pw-toolbar-panel" data-panel="insert">
			<div class="pw-tg">
				<button type="button" class="pw-btn-text" data-cmd="insertTablePrompt" title="Insert Table">Table</button>
				<button type="button" class="pw-btn-text" data-cmd="insertImageUpload" title="Upload Image">Upload Image</button>
				<button type="button" class="pw-btn-text" data-cmd="insertImageUrl" title="Image from URL">Image URL</button>
				<button type="button" class="pw-btn-text" data-cmd="setLink" title="Insert / Edit Link">Link</button>
				<button type="button" class="pw-btn-text" data-cmd="unsetLink" title="Remove Link">Unlink</button>
			</div>
			<div class="pw-tg">
				<button type="button" class="pw-btn-text" data-cmd="blockquote" title="Blockquote">Quote</button>
				<button type="button" class="pw-btn-text" data-cmd="codeBlock" title="Code Block">&lt;/&gt; Code Block</button>
				<button type="button" class="pw-btn-text" data-cmd="calloutInfo" title="Info Callout">Info Box</button>
				<button type="button" class="pw-btn-text" data-cmd="calloutWarn" title="Warning Callout">Warning</button>
				<button type="button" class="pw-btn-text" data-cmd="calloutTip" title="Tip Callout">Tip</button>
			</div>
			<div class="pw-tg">
				<button type="button" class="pw-btn-text" data-cmd="horizontalRule" title="Horizontal Line">Divider</button>
				<button type="button" class="pw-btn-text" data-cmd="pageBreak" title="Page Break">Page Break</button>
				<button type="button" class="pw-btn-text" data-cmd="insertToc" title="Insert Table of Contents">Table of Contents</button>
				<button type="button" class="pw-btn-text" data-cmd="insertDate" title="Insert Current Date">Date</button>
				<select data-select="symbol" title="Insert Symbol">
					<option value="">Symbol</option>
					${SYMBOLS.map((s) => `<option value="${s}">${s}</option>`).join('')}
				</select>
			</div>
		</div>

		<!-- TABLE TAB -->
		<div class="pw-toolbar-panel" data-panel="table">
			<div class="pw-tg">
				<button type="button" class="pw-btn-text" data-cmd="insertTablePrompt">New Table</button>
				<button type="button" class="pw-btn-text" data-cmd="addRowBefore">+ Row Above</button>
				<button type="button" class="pw-btn-text" data-cmd="addRowAfter">+ Row Below</button>
				<button type="button" class="pw-btn-text" data-cmd="deleteRow">- Del Row</button>
			</div>
			<div class="pw-tg">
				<button type="button" class="pw-btn-text" data-cmd="addColumnBefore">+ Col Left</button>
				<button type="button" class="pw-btn-text" data-cmd="addColumnAfter">+ Col Right</button>
				<button type="button" class="pw-btn-text" data-cmd="deleteColumn">- Del Col</button>
			</div>
			<div class="pw-tg">
				<button type="button" class="pw-btn-text" data-cmd="mergeCells">Merge Cells</button>
				<button type="button" class="pw-btn-text" data-cmd="splitCell">Split Cell</button>
				<button type="button" class="pw-btn-text" data-cmd="toggleHeaderRow">Header Row</button>
				<button type="button" class="pw-btn-text" data-cmd="toggleHeaderColumn">Header Col</button>
				<label class="pw-color-wrap" title="Cell Background Shading">
					<span>Bg</span>
					<input type="color" data-color="cellBg" value="#f3f4f6" />
				</label>
				<button type="button" class="pw-btn-text pw-danger" data-cmd="deleteTable">Del Table</button>
			</div>
		</div>

		<!-- LAYOUT & EXPORT TAB -->
		<div class="pw-toolbar-panel" data-panel="layout">
			<div class="pw-tg">
				<select data-select="zoom" title="Zoom">
					<option value="0.75">Zoom: 75%</option>
					<option value="0.9">Zoom: 90%</option>
					<option value="1" selected>Zoom: 100%</option>
					<option value="1.15">Zoom: 115%</option>
					<option value="1.25">Zoom: 125%</option>
				</select>
				<button type="button" class="pw-btn-text" data-action="togglePageMode">A4 Page Layout</button>
				<button type="button" class="pw-btn-text" data-action="toggleOutline">Outline</button>
			</div>
			<div class="pw-tg">
				<button type="button" class="pw-btn-text" data-cmd="printDoc">Print / PDF</button>
				<button type="button" class="pw-btn-text" data-cmd="exportWord">Download (.docx)</button>
				<button type="button" class="pw-btn-text" data-cmd="exportHtml">Export HTML</button>
			</div>
		</div>

		<!-- Contextual Image Bar -->
		<div class="pw-image-bar" style="display:none;">
			<span>Image:</span>
			<button type="button" data-img-width="25%">25%</button>
			<button type="button" data-img-width="50%">50%</button>
			<button type="button" data-img-width="75%">75%</button>
			<button type="button" data-img-width="100%">100%</button>
			<span>|</span>
			<button type="button" data-img-align="left">Left</button>
			<button type="button" data-img-align="center">Center</button>
			<button type="button" data-img-align="right">Right</button>
		</div>

		<!-- Find & Replace Bar -->
		<div class="pw-find-bar" style="display:none;">
			<input type="text" class="pw-find-input" placeholder="Find in document..." />
			<input type="text" class="pw-replace-input" placeholder="Replace with..." />
			<label class="pw-find-cs"><input type="checkbox" class="pw-find-case" /> Aa</label>
			<span class="pw-find-count">0/0</span>
			<button type="button" class="pw-find-prev" title="Previous Match">▲</button>
			<button type="button" class="pw-find-next" title="Next Match">▼</button>
			<button type="button" class="pw-replace-one">Replace</button>
			<button type="button" class="pw-replace-all">Replace All</button>
			<button type="button" class="pw-find-close">✕</button>
		</div>
	</div>`;
}

function createTiptapWordEditor(container, options = {}) {
	const el = typeof container === 'string' ? document.getElementById(container) : container;
	if (!el) throw new Error('Editor container not found');

	const editable = options.editable !== false;
	const docTitle = options.title || 'Document';

	el.innerHTML = `
		<div class="pw-word-shell ${editable ? '' : 'pw-readonly'}">
			${buildToolbarHTML()}
			<div class="pw-workspace-body">
				<aside class="pw-outline-sidebar" style="display:none;">
					<div class="pw-outline-header">Document Outline</div>
					<div class="pw-outline-items"></div>
				</aside>
				<div class="pw-canvas-scroller">
					<div class="pw-page-canvas pw-page-mode" data-zoom="1">
						<div class="pw-tiptap-mount"></div>
					</div>
				</div>
			</div>
			<div class="pw-status-bar">
				<span class="pw-sb-left">
					<span class="pw-word-count">0 words</span> ·
					<span class="pw-char-count">0 characters</span> ·
					<span class="pw-read-time">1 min read</span>
				</span>
				<span class="pw-sb-right">${editable ? 'Tiptap Word Editor' : 'Read-Only View'}</span>
			</div>
		</div>
	`;

	const mount = el.querySelector('.pw-tiptap-mount');
	const pageCanvas = el.querySelector('.pw-page-canvas');
	const outlineSidebar = el.querySelector('.pw-outline-sidebar');
	const outlineItems = el.querySelector('.pw-outline-items');

	let formatPainterMarks = null;
	let formatPainterActive = false;

	const editor = new Editor({
		element: mount,
		editable,
		content: options.content || '',
		extensions: [
			StarterKit.configure({
				heading: { levels: [1, 2, 3, 4, 5, 6] },
			}),
			Underline,
			TextStyle,
			Color,
			FontFamily,
			FontSize,
			LineHeight,
			Indent,
			Highlight.configure({ multicolor: true }),
			Subscript,
			Superscript,
			TextAlign.configure({ types: ['heading', 'paragraph'] }),
			TaskList,
			TaskItem.configure({ nested: true }),
			Link.configure({
				openOnClick: !editable,
				autolink: true,
				linkOnPaste: true,
				protocols: ['http', 'https', 'mailto'],
				validate: (href) => isSafeUrl(href),
			}),
			ResizableImage.configure({ allowBase64: false }),
			Table.configure({ resizable: true }),
			TableRow,
			StyledTableHeader,
			StyledTableCell,
			CharacterCount,
			Placeholder.configure({ placeholder: options.placeholder || 'Start writing your document...' }),
			Typography,
			PageBreak,
			Callout,
			MentionNode,
			createMentionSuggestion(options.getMentionUsers),
			SearchAndReplace,
		],
		editorProps: {
			handlePaste(view, event) {
				if (!editable) return false;
				const items = event.clipboardData?.items || [];
				for (const item of items) {
					if (item.type && item.type.startsWith('image/')) {
						const file = item.getAsFile();
						if (file) {
							event.preventDefault();
							uploadImageFile(file, options.documentName)
								.then((url) => editor.chain().focus().setImage({ src: url }).run())
								.catch((err) => {
									if (window.ProjectWikiUI) {
										window.ProjectWikiUI.showAlert(err.message || 'Image upload failed.', 'red');
									} else if (window.frappe?.show_alert) {
										frappe.show_alert({ message: err.message || 'Image upload failed.', indicator: 'red' });
									}
								});
							return true;
						}
					}
				}
				return false;
			},
			handleDrop(view, event) {
				if (!editable) return false;
				const files = event.dataTransfer?.files || [];
				for (const file of files) {
					if (file.type && file.type.startsWith('image/')) {
						event.preventDefault();
						uploadImageFile(file, options.documentName)
							.then((url) => editor.chain().focus().setImage({ src: url }).run())
							.catch((err) => {
								if (window.frappe?.show_alert) {
									frappe.show_alert({ message: err.message || 'Image upload failed.', indicator: 'red' });
								}
							});
						return true;
					}
				}
				return false;
			},
		},
		onUpdate() {
			updateStatus();
			updateOutline();
			refreshToolbarState();
			if (options.onChange) {
				options.onChange(editor.getHTML(), editor.getJSON());
			}
		},
		onSelectionUpdate() {
			if (formatPainterActive && formatPainterMarks && !editor.state.selection.empty) {
				const chain = editor.chain().focus().unsetAllMarks();
				for (const m of formatPainterMarks) {
					chain.setMark(m.type.name, m.attrs);
				}
				chain.run();
				formatPainterActive = false;
				formatPainterMarks = null;
				el.querySelector('[data-cmd="formatPainter"]')?.classList.remove('is-active');
			}
			refreshToolbarState();
		},
	});

	function updateStatus() {
		const words = editor.storage.characterCount?.words() || 0;
		const chars = editor.storage.characterCount?.characters() || 0;
		const mins = Math.max(1, Math.ceil(words / 200));
		el.querySelector('.pw-word-count').textContent = `${words} word${words === 1 ? '' : 's'}`;
		el.querySelector('.pw-char-count').textContent = `${chars} character${chars === 1 ? '' : 's'}`;
		el.querySelector('.pw-read-time').textContent = `${mins} min read`;
	}

	function updateOutline() {
		if (outlineSidebar.style.display === 'none') return;
		const headings = [];
		editor.state.doc.descendants((node, pos) => {
			if (node.type.name === 'heading') {
				headings.push({ level: node.attrs.level, text: node.textContent || 'Untitled heading', pos });
			}
		});
		if (!headings.length) {
			outlineItems.innerHTML = '<div class="pw-outline-empty">Add headings (H1–H6) to build an outline.</div>';
			return;
		}
		outlineItems.innerHTML = headings
			.map(
				(h) =>
					`<button type="button" class="pw-outline-item pw-ol-${h.level}" data-pos="${h.pos}">${escapeHtml(
						h.text
					)}</button>`
			)
			.join('');
		outlineItems.querySelectorAll('.pw-outline-item').forEach((btn) => {
			btn.addEventListener('click', () => {
				const pos = Number(btn.dataset.pos);
				editor.chain().focus().setTextSelection(pos + 1).run();
				const dom = editor.view.domAtPos(pos + 1)?.node;
				if (dom && dom.scrollIntoView) dom.scrollIntoView({ behavior: 'smooth', block: 'center' });
			});
		});
	}

	function refreshToolbarState() {
		if (!editor.isEditable) return;
		const toggleMap = {
			bold: editor.isActive('bold'),
			italic: editor.isActive('italic'),
			underline: editor.isActive('underline'),
			strike: editor.isActive('strike'),
			subscript: editor.isActive('subscript'),
			superscript: editor.isActive('superscript'),
			code: editor.isActive('code'),
			bulletList: editor.isActive('bulletList'),
			orderedList: editor.isActive('orderedList'),
			taskList: editor.isActive('taskList'),
			blockquote: editor.isActive('blockquote'),
			codeBlock: editor.isActive('codeBlock'),
			alignLeft: editor.isActive({ textAlign: 'left' }),
			alignCenter: editor.isActive({ textAlign: 'center' }),
			alignRight: editor.isActive({ textAlign: 'right' }),
			alignJustify: editor.isActive({ textAlign: 'justify' }),
		};
		Object.entries(toggleMap).forEach(([cmd, active]) => {
			el.querySelector(`[data-cmd="${cmd}"]`)?.classList.toggle('is-active', active);
		});

		const hSel = el.querySelector('[data-select="heading"]');
		if (hSel) {
			let cur = 'p';
			for (let l = 1; l <= 6; l++) {
				if (editor.isActive('heading', { level: l })) {
					cur = `h${l}`;
					break;
				}
			}
			hSel.value = cur;
		}

		const imgBar = el.querySelector('.pw-image-bar');
		if (imgBar) {
			imgBar.style.display = editor.isActive('image') ? 'flex' : 'none';
		}

		// Auto-highlight Table tab when inside a table
		const tableTab = el.querySelector('.pw-ribbon-tab[data-tab="table"]');
		if (tableTab) {
			tableTab.classList.toggle('pw-tab-context', editor.isActive('table'));
		}
	}

	const shellEl = el.querySelector('.pw-word-shell');
	const sbRightEl = el.querySelector('.pw-sb-right');

	function syncShellMode(isEdit) {
		shellEl.classList.toggle('pw-readonly', !isEdit);
		if (sbRightEl) sbRightEl.textContent = isEdit ? 'Tiptap Word Editor' : 'Read-Only View';
		const activeTab = isEdit ? 'home' : 'layout';
		el.querySelectorAll('.pw-ribbon-tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === activeTab));
		el.querySelectorAll('.pw-toolbar-panel').forEach((p) => p.classList.toggle('active', p.dataset.panel === activeTab));
		if (!isEdit && formatPainterActive) {
			formatPainterActive = false;
			formatPainterMarks = null;
			el.querySelector('[data-cmd="formatPainter"]')?.classList.remove('is-active');
		}
	}

	syncShellMode(editable);

	// Ribbon tab switching
	el.querySelectorAll('.pw-ribbon-tab').forEach((tab) => {
		tab.addEventListener('click', () => {
			const target = tab.dataset.tab;
			if (!editor.isEditable && target !== 'layout') return;
			el.querySelectorAll('.pw-ribbon-tab').forEach((t) => t.classList.toggle('active', t === tab));
			el.querySelectorAll('.pw-toolbar-panel').forEach((p) => p.classList.toggle('active', p.dataset.panel === target));
		});
	});

	const triggerUploadImage = () => {
		if (!editor.isEditable) return;
		const input = document.createElement('input');
		input.type = 'file';
		input.accept = 'image/png,image/jpeg,image/gif,image/webp';
		input.onchange = () => {
			const file = input.files?.[0];
			if (!file) return;
			uploadImageFile(file, options.documentName)
				.then((url) => editor.chain().focus().setImage({ src: url }).run())
				.catch((err) => {
					const msg = err.message || 'Image upload failed.';
					if (window.ProjectWikiUI) window.ProjectWikiUI.showAlert(msg, 'red');
					else if (window.frappe?.show_alert) frappe.show_alert({ message: msg, indicator: 'red' });
				});
		};
		input.click();
	};

	const exportFile = (filename, content, mime) => {
		const blob = new Blob([content], { type: mime });
		const a = document.createElement('a');
		a.href = URL.createObjectURL(blob);
		a.download = filename;
		a.click();
		URL.revokeObjectURL(a.href);
	};

	const viewOnlyCmds = new Set(['printDoc', 'exportWord', 'exportHtml']);
	const commands = {
		undo: () => editor.chain().focus().undo().run(),
		redo: () => editor.chain().focus().redo().run(),
		formatPainter: () => {
			if (formatPainterActive) {
				formatPainterActive = false;
				formatPainterMarks = null;
				el.querySelector('[data-cmd="formatPainter"]')?.classList.remove('is-active');
				return;
			}
			const { $from } = editor.state.selection;
			formatPainterMarks = editor.state.storedMarks || $from.marks();
			formatPainterActive = true;
			el.querySelector('[data-cmd="formatPainter"]')?.classList.add('is-active');
		},
		clearFormat: () => editor.chain().focus().unsetAllMarks().clearNodes().run(),
		bold: () => editor.chain().focus().toggleBold().run(),
		italic: () => editor.chain().focus().toggleItalic().run(),
		underline: () => editor.chain().focus().toggleUnderline().run(),
		strike: () => editor.chain().focus().toggleStrike().run(),
		subscript: () => editor.chain().focus().toggleSubscript().run(),
		superscript: () => editor.chain().focus().toggleSuperscript().run(),
		code: () => editor.chain().focus().toggleCode().run(),
		unsetHighlight: () => editor.chain().focus().unsetHighlight().run(),
		alignLeft: () => editor.chain().focus().setTextAlign('left').run(),
		alignCenter: () => editor.chain().focus().setTextAlign('center').run(),
		alignRight: () => editor.chain().focus().setTextAlign('right').run(),
		alignJustify: () => editor.chain().focus().setTextAlign('justify').run(),
		bulletList: () => editor.chain().focus().toggleBulletList().run(),
		orderedList: () => editor.chain().focus().toggleOrderedList().run(),
		taskList: () => editor.chain().focus().toggleTaskList().run(),
		indent: () => editor.chain().focus().increaseIndent().run(),
		outdent: () => editor.chain().focus().decreaseIndent().run(),
		blockquote: () => editor.chain().focus().toggleBlockquote().run(),
		codeBlock: () => editor.chain().focus().toggleCodeBlock().run(),
		calloutInfo: () => editor.chain().focus().setCallout('info').run(),
		calloutWarn: () => editor.chain().focus().setCallout('warning').run(),
		calloutTip: () => editor.chain().focus().setCallout('tip').run(),
		horizontalRule: () => editor.chain().focus().setHorizontalRule().run(),
		pageBreak: () => editor.chain().focus().insertPageBreak().run(),
		insertImageUpload: triggerUploadImage,
		insertImageUrl: () => {
			window.ProjectWikiUI.openModal({
				title: 'Insert Image from URL',
				subtitle: 'Paste an HTTPS image link or internal file path.',
				submitLabel: 'Insert Image',
				fields: [
					{
						name: 'url',
						label: 'Image URL',
						type: 'text',
						required: true,
						placeholder: 'https://example.com/diagram.png or /private/files/...',
						validate: (val) => (isSafeUrl(val) ? null : 'Please enter a valid http(s) or internal /files/ URL.'),
					},
				],
				onSubmit: (vals, ctx) => {
					editor.chain().focus().setImage({ src: vals.url.trim() }).run();
					ctx.close();
				},
			});
		},
		setLink: () => {
			const prev = editor.getAttributes('link').href || '';
			window.ProjectWikiUI.openModal({
				title: prev ? 'Edit Link' : 'Insert Link',
				submitLabel: 'Apply Link',
				extraAction: prev
					? {
						label: 'Remove Link',
						onClick: () => editor.chain().focus().extendMarkRange('link').unsetLink().run(),
					}
					: null,
				fields: [
					{
						name: 'url',
						label: 'Destination URL',
						type: 'text',
						value: prev,
						required: true,
						placeholder: 'https://example.com or mailto:user@example.com',
						validate: (val) => (isSafeUrl(val) ? null : 'Only http(s), mailto, or relative links are allowed.'),
					},
				],
				onSubmit: (vals, ctx) => {
					editor.chain().focus().extendMarkRange('link').setLink({ href: vals.url.trim() }).run();
					ctx.close();
				},
			});
		},
		unsetLink: () => editor.chain().focus().unsetLink().run(),
		insertTablePrompt: () => {
			window.ProjectWikiUI.openModal({
				title: 'Insert Table',
				submitLabel: 'Insert Table',
				inlinePair: true,
				fields: [
					{
						name: 'rows',
						label: 'Rows',
						type: 'number',
						value: 3,
						min: 1,
						max: 50,
						required: true,
						validate: (v) => (parseInt(v, 10) >= 1 && parseInt(v, 10) <= 50 ? null : 'Rows must be between 1 and 50.'),
					},
					{
						name: 'cols',
						label: 'Columns',
						type: 'number',
						value: 3,
						min: 1,
						max: 20,
						required: true,
						validate: (v) => (parseInt(v, 10) >= 1 && parseInt(v, 10) <= 20 ? null : 'Columns must be between 1 and 20.'),
					},
				],
				onSubmit: (vals, ctx) => {
					const rows = parseInt(vals.rows, 10);
					const cols = parseInt(vals.cols, 10);
					editor.chain().focus().insertTable({ rows, cols, withHeaderRow: true }).run();
					ctx.close();
				},
			});
		},
		addRowBefore: () => editor.chain().focus().addRowBefore().run(),
		addRowAfter: () => editor.chain().focus().addRowAfter().run(),
		deleteRow: () => editor.chain().focus().deleteRow().run(),
		addColumnBefore: () => editor.chain().focus().addColumnBefore().run(),
		addColumnAfter: () => editor.chain().focus().addColumnAfter().run(),
		deleteColumn: () => editor.chain().focus().deleteColumn().run(),
		mergeCells: () => editor.chain().focus().mergeCells().run(),
		splitCell: () => editor.chain().focus().splitCell().run(),
		toggleHeaderRow: () => editor.chain().focus().toggleHeaderRow().run(),
		toggleHeaderColumn: () => editor.chain().focus().toggleHeaderColumn().run(),
		deleteTable: () => editor.chain().focus().deleteTable().run(),
		insertDate: () => editor.chain().focus().insertContent(new Date().toLocaleDateString()).run(),
		insertToc: () => {
			const headings = [];
			editor.state.doc.descendants((node) => {
				if (node.type.name === 'heading' && node.textContent.trim()) {
					headings.push({ level: node.attrs.level, text: node.textContent.trim() });
				}
			});
			const items = headings.length
				? headings.map((h) => `<li>${'&nbsp;&nbsp;'.repeat(h.level - 1)}${escapeHtml(h.text)}</li>`).join('')
				: '<li><em>Add headings to populate Table of Contents</em></li>';
			editor
				.chain()
				.focus()
				.insertContent(`<div data-callout="true" data-variant="info"><p><strong>Table of Contents</strong></p><ul>${items}</ul></div>`)
				.run();
		},
		printDoc: () => {
			const w = window.open('', '_blank');
			if (!w) return;
			w.document.write(
				`<!doctype html><html><head><title>${escapeHtml(docTitle)}</title><style>body{font-family:Inter,Arial,sans-serif;padding:32px 48px;line-height:1.65;color:#111}table{border-collapse:collapse;width:100%}th,td{border:1px solid #cbd5e1;padding:8px 10px}th{background:#f8fafc}img{max-width:100%}.pw-page-break{page-break-after:always;visibility:hidden}blockquote{border-left:3px solid #2563eb;padding-left:12px;color:#475569}</style></head><body><h1>${escapeHtml(docTitle)}</h1>${editor.getHTML()}</body></html>`
			);
			w.document.close();
			w.print();
		},
		exportWord: () => {
			if (options.documentName) {
				window.location.href = '/api/method/project_wiki.api.documents.download_docx?name=' + encodeURIComponent(options.documentName);
				return;
			}
			const html = `<html xmlns:o='urn:schemas-microsoft-com:office:office' xmlns:w='urn:schemas-microsoft-com:office:word' xmlns='http://www.w3.org/TR/REC-html40'><head><meta charset='utf-8'><title>${escapeHtml(docTitle)}</title><style>body{font-family:Calibri,Arial,sans-serif;line-height:1.5}table{border-collapse:collapse;width:100%}td,th{border:1px solid #999;padding:6px}</style></head><body><h1>${escapeHtml(docTitle)}</h1>${editor.getHTML()}</body></html>`;
			exportFile(`${docTitle.replace(/[^a-z0-9-_]+/gi, '_')}.doc`, html, 'application/msword');
		},
		exportHtml: () => {
			const html = `<!doctype html><html><head><meta charset="utf-8"><title>${escapeHtml(docTitle)}</title></head><body><h1>${escapeHtml(docTitle)}</h1>${editor.getHTML()}</body></html>`;
			exportFile(`${docTitle.replace(/[^a-z0-9-_]+/gi, '_')}.html`, html, 'text/html');
		},
	};

	el.querySelectorAll('[data-cmd]').forEach((btn) => {
		btn.addEventListener('click', (e) => {
			e.preventDefault();
			const cmd = btn.dataset.cmd;
			if (!viewOnlyCmds.has(cmd) && !editor.isEditable) return;
			if (commands[cmd]) commands[cmd]();
			refreshToolbarState();
		});
	});

	el.querySelector('[data-select="heading"]')?.addEventListener('change', (e) => {
		if (!editor.isEditable) return;
		const v = e.target.value;
		if (v === 'p') editor.chain().focus().setParagraph().run();
		else editor.chain().focus().toggleHeading({ level: Number(v.replace('h', '')) }).run();
	});

	el.querySelector('[data-select="fontFamily"]')?.addEventListener('change', (e) => {
		if (!editor.isEditable) return;
		if (e.target.value) editor.chain().focus().setFontFamily(e.target.value).run();
		else editor.chain().focus().unsetFontFamily().run();
	});

	el.querySelector('[data-select="fontSize"]')?.addEventListener('change', (e) => {
		if (!editor.isEditable) return;
		if (e.target.value) editor.chain().focus().setFontSize(e.target.value).run();
		else editor.chain().focus().unsetFontSize().run();
	});

	el.querySelector('[data-select="lineHeight"]')?.addEventListener('change', (e) => {
		if (!editor.isEditable) return;
		if (e.target.value) editor.chain().focus().setLineHeight(e.target.value).run();
		else editor.chain().focus().unsetLineHeight().run();
	});

	el.querySelector('[data-select="symbol"]')?.addEventListener('change', (e) => {
		if (!editor.isEditable) return;
		if (e.target.value) {
			editor.chain().focus().insertContent(e.target.value).run();
			e.target.value = '';
		}
	});

	el.querySelector('[data-select="zoom"]')?.addEventListener('change', (e) => {
		pageCanvas.style.zoom = e.target.value;
	});

	el.querySelector('[data-color="text"]')?.addEventListener('input', (e) => {
		if (!editor.isEditable) return;
		editor.chain().focus().setColor(e.target.value).run();
	});

	el.querySelector('[data-color="highlight"]')?.addEventListener('input', (e) => {
		if (!editor.isEditable) return;
		editor.chain().focus().setHighlight({ color: e.target.value }).run();
	});

	el.querySelector('[data-color="cellBg"]')?.addEventListener('input', (e) => {
		if (!editor.isEditable) return;
		editor.chain().focus().setCellAttribute('backgroundColor', e.target.value).run();
	});

	el.querySelectorAll('[data-img-width]').forEach((btn) => {
		btn.addEventListener('click', () => {
			if (!editor.isEditable) return;
			editor.chain().focus().updateAttributes('image', { width: btn.dataset.imgWidth }).run();
		});
	});

	el.querySelectorAll('[data-img-align]').forEach((btn) => {
		btn.addEventListener('click', () => {
			if (!editor.isEditable) return;
			editor.chain().focus().updateAttributes('image', { align: btn.dataset.imgAlign }).run();
		});
	});

	// Quick view actions
	el.querySelectorAll('[data-action="togglePageMode"]').forEach((btn) => {
		btn.addEventListener('click', () => pageCanvas.classList.toggle('pw-page-mode'));
	});

	el.querySelectorAll('[data-action="toggleOutline"]').forEach((btn) => {
		btn.addEventListener('click', () => {
			const open = outlineSidebar.style.display === 'none';
			outlineSidebar.style.display = open ? 'block' : 'none';
			if (open) updateOutline();
		});
	});

	// Find & Replace wiring
	const findBar = el.querySelector('.pw-find-bar');
	const findInput = el.querySelector('.pw-find-input');
	const replaceInput = el.querySelector('.pw-replace-input');
	const findCase = el.querySelector('.pw-find-case');
	const findCount = el.querySelector('.pw-find-count');

	const refreshSearch = () => {
		editor.storage.searchAndReplace.searchTerm = findInput.value;
		editor.storage.searchAndReplace.caseSensitive = findCase.checked;
		editor.view.dispatch(editor.state.tr);
		const total = editor.storage.searchAndReplace.results.length;
		const idx = total ? editor.storage.searchAndReplace.currentIndex + 1 : 0;
		findCount.textContent = `${idx}/${total}`;
	};

	const jumpMatch = (delta) => {
		const res = editor.storage.searchAndReplace.results;
		if (!res.length) return;
		const next = (editor.storage.searchAndReplace.currentIndex + delta + res.length) % res.length;
		editor.storage.searchAndReplace.currentIndex = next;
		editor.view.dispatch(editor.state.tr);
		const match = res[next];
		editor.commands.setTextSelection({ from: match.from, to: match.to });
		const dom = editor.view.domAtPos(match.from)?.node;
		if (dom && dom.scrollIntoView) dom.scrollIntoView({ behavior: 'smooth', block: 'center' });
		findCount.textContent = `${next + 1}/${res.length}`;
	};

	const toggleFindBar = (forceOpen) => {
		const show = forceOpen !== undefined ? forceOpen : findBar.style.display === 'none';
		findBar.style.display = show ? 'flex' : 'none';
		if (show) findInput.focus();
		else {
			findInput.value = '';
			refreshSearch();
		}
	};

	el.querySelector('[data-action="toggleFindReplace"]')?.addEventListener('click', () => toggleFindBar());
	findBar.querySelector('.pw-find-close')?.addEventListener('click', () => toggleFindBar(false));
	findInput.addEventListener('input', refreshSearch);
	findCase.addEventListener('change', refreshSearch);
	findBar.querySelector('.pw-find-next')?.addEventListener('click', () => jumpMatch(1));
	findBar.querySelector('.pw-find-prev')?.addEventListener('click', () => jumpMatch(-1));

	findBar.querySelector('.pw-replace-one')?.addEventListener('click', () => {
		if (!editor.isEditable) return;
		const res = editor.storage.searchAndReplace.results;
		if (!res.length) return;
		const cur = res[editor.storage.searchAndReplace.currentIndex] || res[0];
		editor.chain().focus().insertContentAt({ from: cur.from, to: cur.to }, replaceInput.value).run();
		refreshSearch();
	});

	findBar.querySelector('.pw-replace-all')?.addEventListener('click', () => {
		if (!editor.isEditable) return;
		const res = [...editor.storage.searchAndReplace.results].reverse();
		if (!res.length) return;
		const tr = editor.state.tr;
		for (const m of res) {
			tr.insertText(replaceInput.value, m.from, m.to);
		}
		editor.view.dispatch(tr);
		refreshSearch();
	});

	el.addEventListener('keydown', (e) => {
		if ((e.ctrlKey || e.metaKey) && (e.key.toLowerCase() === 'f' || e.key.toLowerCase() === 'h')) {
			e.preventDefault();
			toggleFindBar(true);
		}
	});

	updateStatus();
	refreshToolbarState();

	return {
		editor,
		getHTML: () => editor.getHTML(),
		getJSON: () => editor.getJSON(),
		getText: () => editor.getText(),
		setContent: (html) => {
			editor.commands.setContent(html || '', false);
			updateStatus();
			updateOutline();
		},
		setEditable: (val) => {
			const next = Boolean(val);
			editor.setEditable(next);
			syncShellMode(next);
			refreshToolbarState();
		},
		getSelectedText: () => {
			const { from, to } = editor.state.selection;
			return editor.state.doc.textBetween(from, to, ' ');
		},
		destroy: () => editor.destroy(),
	};
}

if (typeof window !== 'undefined') {
	window.ProjectWikiTiptap = { create: createTiptapWordEditor };
}
