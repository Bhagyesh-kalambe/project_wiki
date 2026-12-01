import io
import mimetypes
import os
import re
import zipfile
from xml.sax.saxutils import escape

import frappe
from bs4 import BeautifulSoup, NavigableString, Tag
from PIL import Image, UnidentifiedImageError

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MAX_IMAGE_WIDTH_EMU = 5486400  # 6.0 inches at 914400 EMU/inch
MAX_IMAGE_HEIGHT_EMU = 6858000  # 7.5 inches
EMU_PER_PX = 9525  # 914400 / 96

SAFE_HREF_RE = re.compile(r"^(https?://|mailto:)", re.IGNORECASE)
HEX_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{6})$")
RGB_COLOR_RE = re.compile(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)")


def _parse_hex_color(css_val):
	if not css_val:
		return None
	val = css_val.strip()
	m = HEX_COLOR_RE.match(val)
	if m:
		return m.group(1).upper()
	m2 = RGB_COLOR_RE.search(val)
	if m2:
		r, g, b = (min(255, int(m2.group(i))) for i in (1, 2, 3))
		return f"{r:02X}{g:02X}{b:02X}"
	return None


def _parse_style(style_attr):
	styles = {}
	for part in (style_attr or "").split(";"):
		if ":" in part:
			k, v = part.split(":", 1)
			styles[k.strip().lower()] = v.strip()
	return styles


def _can_read_private_file(file_url, document_name=None, user=None):
	"""Ensure /private/files/ embeds only load files belonging to this doc or readable by the caller."""
	meta = frappe.db.get_value(
		"File",
		{"file_url": file_url},
		["attached_to_doctype", "attached_to_name", "owner"],
		as_dict=True,
	)
	if not meta:
		return False
	if document_name and meta.attached_to_doctype == "Wiki Document" and meta.attached_to_name == document_name:
		return True
	if not user:
		return False

	from project_wiki.permissions import can_read_doc, is_admin

	if is_admin(user):
		return True
	if meta.attached_to_doctype == "Wiki Document" and meta.attached_to_name:
		try:
			return bool(can_read_doc(meta.attached_to_name, user))
		except Exception:
			return False
	if not meta.attached_to_doctype and meta.owner == user:
		return True
	return False


def _resolve_local_image(src, document_name=None, user=None):
	"""Safely read local Frappe /files/ or authorized /private/files/ image bytes without path traversal."""
	if not src or not isinstance(src, str):
		return None
	clean = src.split("?", 1)[0].strip()
	site_root = os.path.realpath(frappe.get_site_path())
	if clean.startswith("/private/files/"):
		if not _can_read_private_file(clean, document_name=document_name, user=user):
			return None
		rel = clean[len("/private/files/"):]
		base_dir = os.path.realpath(frappe.get_site_path("private", "files"))
	elif clean.startswith("/files/"):
		rel = clean[len("/files/"):]
		base_dir = os.path.realpath(frappe.get_site_path("public", "files"))
	else:
		return None

	target = os.path.realpath(os.path.join(base_dir, rel))
	if not target.startswith(base_dir + os.sep) or not target.startswith(site_root + os.sep):
		return None
	if not os.path.isfile(target):
		return None

	with open(target, "rb") as f:
		raw = f.read(15 * 1024 * 1024)

	try:
		with Image.open(io.BytesIO(raw)) as img:
			fmt = (img.format or "").upper()
			w_px, h_px = img.size
	except (UnidentifiedImageError, OSError, ValueError):
		return None

	ext_map = {"PNG": "png", "JPEG": "jpg", "GIF": "gif", "WEBP": "png"}
	if fmt not in ext_map:
		return None
	if fmt == "WEBP":
		out = io.BytesIO()
		with Image.open(io.BytesIO(raw)) as img:
			img.convert("RGBA").save(out, format="PNG")
		raw = out.getvalue()
	return raw, ext_map[fmt], max(1, w_px), max(1, h_px)


class _DocxBuilder:
	def __init__(self, document_name=None, user=None):
		self.document_name = document_name
		self.user = user
		self.body_parts = []
		self.rels = []
		self.media = []  # (filename, bytes, ext)
		self.used_exts = set()
		self._rel_seq = 1
		self._docpr_seq = 1

	def _next_rid(self):
		rid = f"rId{self._rel_seq}"
		self._rel_seq += 1
		return rid

	def add_hyperlink_rel(self, url):
		rid = self._next_rid()
		self.rels.append(
			f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
			f'Target="{escape(url)}" TargetMode="External"/>'
		)
		return rid

	def add_image_rel(self, img_bytes, ext):
		idx = len(self.media) + 1
		fname = f"image{idx}.{ext}"
		self.media.append((fname, img_bytes, ext))
		self.used_exts.add(ext)
		rid = self._next_rid()
		self.rels.append(
			f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
			f'Target="media/{fname}"/>'
		)
		return rid

	def _run_xml(self, text, fmt=None):
		fmt = fmt or {}
		rpr = []
		if fmt.get("bold"):
			rpr.append("<w:b/>")
		if fmt.get("italic"):
			rpr.append("<w:i/>")
		if fmt.get("underline"):
			rpr.append('<w:u w:val="single"/>')
		if fmt.get("strike"):
			rpr.append("<w:strike/>")
		if fmt.get("sub"):
			rpr.append('<w:vertAlign w:val="subscript"/>')
		if fmt.get("sup"):
			rpr.append('<w:vertAlign w:val="superscript"/>')
		if fmt.get("code"):
			rpr.append('<w:rFonts w:ascii="Courier New" w:hAnsi="Courier New"/>')
			rpr.append('<w:shd w:val="clear" w:color="auto" w:fill="F1F5F9"/>')
		if fmt.get("color"):
			rpr.append(f'<w:color w:val="{fmt["color"]}"/>')
		if fmt.get("highlight"):
			rpr.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{fmt["highlight"]}"/>')
		if fmt.get("link"):
			rpr.append('<w:color w:val="2563EB"/><w:u w:val="single"/>')

		rpr_xml = f"<w:rPr>{''.join(rpr)}</w:rPr>" if rpr else ""
		parts = text.split("\n")
		inner = []
		for i, chunk in enumerate(parts):
			if i > 0:
				inner.append("<w:br/>")
			if chunk:
				inner.append(f'<w:t xml:space="preserve">{escape(chunk)}</w:t>')
		if not inner:
			return ""
		return f"<w:r>{rpr_xml}{''.join(inner)}</w:r>"

	def _image_run_xml(self, src):
		resolved = _resolve_local_image(src, document_name=self.document_name, user=self.user)
		if not resolved:
			return ""
		raw, ext, w_px, h_px = resolved
		cx = w_px * EMU_PER_PX
		cy = h_px * EMU_PER_PX
		if cx > MAX_IMAGE_WIDTH_EMU:
			scale = MAX_IMAGE_WIDTH_EMU / cx
			cx = int(cx * scale)
			cy = int(cy * scale)
		if cy > MAX_IMAGE_HEIGHT_EMU:
			scale = MAX_IMAGE_HEIGHT_EMU / cy
			cx = int(cx * scale)
			cy = int(cy * scale)

		rid = self.add_image_rel(raw, ext)
		doc_id = self._docpr_seq
		self._docpr_seq += 1
		return (
			f"<w:r><w:drawing>"
			f'<wp:inline distT="0" distB="0" distL="0" distR="0" '
			f'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
			f'<wp:extent cx="{cx}" cy="{cy}"/>'
			f'<wp:docPr id="{doc_id}" name="Image {doc_id}"/>'
			f'<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
			f'<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
			f'<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
			f'<pic:nvPicPr><pic:cNvPr id="{doc_id}" name="Image {doc_id}"/><pic:cNvPicPr/></pic:nvPicPr>'
			f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
			f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
			f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
			f"</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>"
		)

	def _collect_inline(self, node, fmt=None):
		fmt = dict(fmt or {})
		out = []
		for child in node.children:
			if isinstance(child, NavigableString):
				txt = str(child)
				if txt:
					r = self._run_xml(txt, fmt)
					if r:
						out.append(r)
			elif isinstance(child, Tag):
				tag = child.name.lower()
				if tag == "br":
					out.append("<w:r><w:br/></w:r>")
				elif tag == "img":
					img_run = self._image_run_xml(child.get("src"))
					if img_run:
						out.append(img_run)
				elif tag == "a":
					href = (child.get("href") or "").strip()
					link_fmt = dict(fmt)
					link_fmt["link"] = True
					inner_runs = self._collect_inline(child, link_fmt)
					if SAFE_HREF_RE.match(href) and inner_runs:
						rid = self.add_hyperlink_rel(href)
						out.append(f'<w:hyperlink r:id="{rid}">{"".join(inner_runs)}</w:hyperlink>')
					else:
						out.extend(inner_runs)
				else:
					sub_fmt = dict(fmt)
					if tag in ("strong", "b"):
						sub_fmt["bold"] = True
					elif tag in ("em", "i"):
						sub_fmt["italic"] = True
					elif tag == "u":
						sub_fmt["underline"] = True
					elif tag in ("s", "del", "strike"):
						sub_fmt["strike"] = True
					elif tag == "sub":
						sub_fmt["sub"] = True
					elif tag == "sup":
						sub_fmt["sup"] = True
					elif tag == "code":
						sub_fmt["code"] = True
					elif tag == "mark":
						sub_fmt["highlight"] = _parse_hex_color(child.get("data-color")) or "FEF08A"

					styles = _parse_style(child.get("style"))
					if styles.get("color"):
						c = _parse_hex_color(styles["color"])
						if c:
							sub_fmt["color"] = c
					if styles.get("background-color"):
						bg = _parse_hex_color(styles["background-color"])
						if bg:
							sub_fmt["highlight"] = bg
					out.extend(self._collect_inline(child, sub_fmt))
		return out

	def _paragraph_xml(self, runs_xml, style=None, align=None, indent_level=0, num_id=None, num_ilvl=0, ppr_extra=""):
		ppr = []
		if style:
			ppr.append(f'<w:pStyle w:val="{style}"/>')
		if num_id is not None:
			ppr.append(f'<w:numPr><w:ilvl w:val="{num_ilvl}"/><w:numId w:val="{num_id}"/></w:numPr>')
		if align in ("left", "center", "right", "both"):
			ppr.append(f'<w:jc w:val="{align}"/>')
		if indent_level > 0 and num_id is None:
			ppr.append(f'<w:ind w:left="{indent_level * 360}"/>')
		if ppr_extra:
			ppr.append(ppr_extra)
		ppr_xml = f"<w:pPr>{''.join(ppr)}</w:pPr>" if ppr else ""
		return f"<w:p>{ppr_xml}{''.join(runs_xml)}</w:p>"

	def _align_from_tag(self, tag):
		styles = _parse_style(tag.get("style"))
		ta = (styles.get("text-align") or "").lower()
		return "both" if ta == "justify" else (ta if ta in ("left", "center", "right") else None)

	def _indent_from_tag(self, tag):
		styles = _parse_style(tag.get("style"))
		ml = styles.get("margin-left", "")
		m = re.match(r"(\d+)", ml)
		return min(8, int(m.group(1)) // 32) if m else 0

	def _process_list(self, list_tag, num_id, level=0):
		out = []
		is_task = list_tag.get("data-type") == "taskList"
		for li in list_tag.find_all("li", recursive=False):
			prefix = ""
			if is_task:
				checked = li.get("data-checked") == "true"
				cb = li.find("input", {"type": "checkbox"})
				if cb and cb.has_attr("checked"):
					checked = True
				prefix = "☑ " if checked else "☐ "

			# Direct text / paragraphs inside li, plus nested lists
			inline_children = [c for c in li.children if not (isinstance(c, Tag) and c.name.lower() in ("ul", "ol"))]
			wrapper = BeautifulSoup("", "lxml").new_tag("span")
			for c in inline_children:
				if isinstance(c, Tag) and c.name.lower() == "label":
					continue
				if isinstance(c, Tag) and c.name.lower() in ("p", "div"):
					for inner in list(c.children):
						wrapper.append(inner)
				else:
					wrapper.append(c)

			runs = []
			if prefix:
				runs.append(self._run_xml(prefix))
			runs.extend(self._collect_inline(wrapper))
			out.append(
				self._paragraph_xml(
					runs,
					num_id=None if is_task else num_id,
					num_ilvl=min(level, 8),
					indent_level=(level + 1) if is_task else 0,
				)
			)

			for sub in li.find_all(["ul", "ol"], recursive=False):
				sub_num = 1 if sub.name.lower() == "ul" else 2
				out.extend(self._process_list(sub, sub_num, level + 1))
		return out

	def _process_table(self, table_tag):
		rows_xml = []
		for tr in table_tag.find_all("tr"):
			cells_xml = []
			for cell in tr.find_all(["th", "td"], recursive=False):
				is_hdr = cell.name.lower() == "th"
				styles = _parse_style(cell.get("style"))
				bg = _parse_hex_color(styles.get("background-color")) or ("F8FAFC" if is_hdr else None)
				colspan = int(cell.get("colspan") or 1)
				tcpr = [
					'<w:tcBorders><w:top w:val="single" w:sz="4" w:color="CBD5E1"/>'
					'<w:left w:val="single" w:sz="4" w:color="CBD5E1"/>'
					'<w:bottom w:val="single" w:sz="4" w:color="CBD5E1"/>'
					'<w:right w:val="single" w:sz="4" w:color="CBD5E1"/></w:tcBorders>'
				]
				if colspan > 1:
					tcpr.append(f'<w:gridSpan w:val="{colspan}"/>')
				if bg:
					tcpr.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{bg}"/>')

				cell_blocks = self._process_container(cell, default_bold=is_hdr)
				if not cell_blocks:
					cell_blocks = ["<w:p/>"]
				cells_xml.append(f'<w:tc><w:tcPr>{"".join(tcpr)}</w:tcPr>{"".join(cell_blocks)}</w:tc>')
			if cells_xml:
				rows_xml.append(f"<w:tr>{''.join(cells_xml)}</w:tr>")
		if not rows_xml:
			return ""
		tbl_pr = (
			'<w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
			'<w:tblCellMar><w:top w:w="90" w:type="dxa"/><w:left w:w="120" w:type="dxa"/>'
			'<w:bottom w:w="90" w:type="dxa"/><w:right w:w="120" w:type="dxa"/></w:tblCellMar>'
			"</w:tblPr>"
		)
		return f"<w:tbl>{tbl_pr}{''.join(rows_xml)}</w:tbl><w:p/>"

	def _process_container(self, container, default_bold=False):
		out = []
		base_fmt = {"bold": True} if default_bold else {}
		for node in container.children:
			if isinstance(node, NavigableString):
				txt = str(node)
				if txt.strip():
					out.append(self._paragraph_xml([self._run_xml(txt, base_fmt)]))
			elif isinstance(node, Tag):
				tag = node.name.lower()
				if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
					level = tag[1]
					out.append(
						self._paragraph_xml(
							self._collect_inline(node, base_fmt),
							style=f"Heading{level}",
							align=self._align_from_tag(node),
							indent_level=self._indent_from_tag(node),
						)
					)
				elif tag == "p":
					out.append(
						self._paragraph_xml(
							self._collect_inline(node, base_fmt),
							align=self._align_from_tag(node),
							indent_level=self._indent_from_tag(node),
						)
					)
				elif tag == "ul":
					out.extend(self._process_list(node, num_id=1))
				elif tag == "ol":
					out.extend(self._process_list(node, num_id=2))
				elif tag == "blockquote":
					ppr_extra = (
						'<w:pBdr><w:left w:val="single" w:sz="18" w:space="8" w:color="2563EB"/></w:pBdr>'
						'<w:ind w:left="360"/>'
					)
					out.append(self._paragraph_xml(self._collect_inline(node, {"italic": True, "color": "475569"}), ppr_extra=ppr_extra))
				elif tag == "pre":
					code_text = node.get_text()
					ppr_extra = (
						'<w:shd w:val="clear" w:color="auto" w:fill="F1F5F9"/>'
						'<w:pBdr><w:top w:val="single" w:sz="4" w:space="4" w:color="CBD5E1"/>'
						'<w:left w:val="single" w:sz="4" w:space="6" w:color="CBD5E1"/>'
						'<w:bottom w:val="single" w:sz="4" w:space="4" w:color="CBD5E1"/>'
						'<w:right w:val="single" w:sz="4" w:space="6" w:color="CBD5E1"/></w:pBdr>'
					)
					out.append(self._paragraph_xml([self._run_xml(code_text, {"code": True})], ppr_extra=ppr_extra))
				elif tag == "table":
					tbl = self._process_table(node)
					if tbl:
						out.append(tbl)
				elif tag == "hr":
					out.append('<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="CBD5E1"/></w:pBdr></w:pPr></w:p>')
				elif tag == "img":
					img_run = self._image_run_xml(node.get("src"))
					if img_run:
						out.append(self._paragraph_xml([img_run]))
				elif tag == "div" and node.get("data-page-break") == "true":
					out.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
				elif tag == "div" and node.get("data-callout") == "true":
					variant = node.get("data-variant") or "info"
					colors = {
						"info": ("2563EB", "EFF6FF"),
						"warning": ("D97706", "FFFBEB"),
						"tip": ("059669", "ECFDF5"),
					}
					bdr, fill = colors.get(variant, colors["info"])
					ppr_extra = (
						f'<w:pBdr><w:left w:val="single" w:sz="24" w:space="8" w:color="{bdr}"/></w:pBdr>'
						f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>'
					)
					out.append(self._paragraph_xml([self._run_xml(node.get_text(" ", strip=True))], ppr_extra=ppr_extra))
				else:
					out.extend(self._process_container(node, default_bold=default_bold))
		return out

	def build(self, title, html, meta_line=None):
		# Document Title + Metadata Header
		self.body_parts.append(self._paragraph_xml([self._run_xml(title or "Untitled Document")], style="Title"))
		if meta_line:
			self.body_parts.append(
				self._paragraph_xml(
					[self._run_xml(meta_line, {"color": "64748B"})],
					ppr_extra='<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="6" w:color="E2E8F0"/></w:pBdr>',
				)
			)

		soup = BeautifulSoup(html or "<p></p>", "lxml")
		root = soup.body or soup
		self.body_parts.extend(self._process_container(root))

		document_xml = (
			'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
			f'<w:document xmlns:w="{W_NS}" xmlns:r="{R_NS}">'
			"<w:body>"
			f"{''.join(self.body_parts)}"
			'<w:sectPr><w:pgSz w:w="12240" w:h="15840"/>'
			'<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>'
			"</w:body></w:document>"
		)

		styles_xml = (
			'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
			f'<w:styles xmlns:w="{W_NS}">'
			'<w:docDefaults><w:rPrDefault><w:rPr>'
			'<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/><w:sz w:val="22"/><w:color w:val="111827"/>'
			"</w:rPr></w:rPrDefault>"
			'<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
			"</w:docDefaults>"
			'<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
			'<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/>'
			'<w:pPr><w:spacing w:after="160"/></w:pPr>'
			'<w:rPr><w:b/><w:sz w:val="44"/><w:color w:val="0F172A"/></w:rPr></w:style>'
			'<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>'
			'<w:pPr><w:spacing w:before="240" w:after="100"/></w:pPr><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style>'
			'<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>'
			'<w:pPr><w:spacing w:before="200" w:after="80"/></w:pPr><w:rPr><w:b/><w:sz w:val="30"/></w:rPr></w:style>'
			'<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/>'
			'<w:pPr><w:spacing w:before="160" w:after="60"/></w:pPr><w:rPr><w:b/><w:sz w:val="26"/></w:rPr></w:style>'
			'<w:style w:type="paragraph" w:styleId="Heading4"><w:name w:val="heading 4"/>'
			'<w:pPr><w:spacing w:before="140" w:after="40"/></w:pPr><w:rPr><w:b/><w:sz w:val="24"/></w:rPr></w:style>'
			'<w:style w:type="paragraph" w:styleId="Heading5"><w:name w:val="heading 5"/>'
			'<w:pPr><w:spacing w:before="120" w:after="40"/></w:pPr><w:rPr><w:b/><w:sz w:val="22"/></w:rPr></w:style>'
			'<w:style w:type="paragraph" w:styleId="Heading6"><w:name w:val="heading 6"/>'
			'<w:pPr><w:spacing w:before="100" w:after="40"/></w:pPr><w:rPr><w:b/><w:sz w:val="20"/></w:rPr></w:style>'
			"</w:styles>"
		)

		numbering_xml = (
			'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
			f'<w:numbering xmlns:w="{W_NS}">'
			'<w:abstractNum w:abstractNumId="1">'
			+ "".join(
				f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/>'
				f'<w:pPr><w:ind w:left="{(i + 1) * 720}" w:hanging="360"/></w:pPr></w:lvl>'
				for i in range(9)
			)
			+ "</w:abstractNum>"
			'<w:abstractNum w:abstractNumId="2">'
			+ "".join(
				f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%{i + 1}."/>'
				f'<w:pPr><w:ind w:left="{(i + 1) * 720}" w:hanging="360"/></w:pPr></w:lvl>'
				for i in range(9)
			)
			+ "</w:abstractNum>"
			'<w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>'
			'<w:num w:numId="2"><w:abstractNumId w:val="2"/></w:num>'
			"</w:numbering>"
		)

		doc_rels_xml = (
			'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
			'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
			'<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
			'<Relationship Id="rIdNumbering" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>'
			f"{''.join(self.rels)}"
			"</Relationships>"
		)

		root_rels_xml = (
			'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
			'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
			'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
			"</Relationships>"
		)

		img_defaults = "".join(
			f'<Default Extension="{ext}" ContentType="{mimetypes.types_map.get("." + ext, "image/png")}"/>'
			for ext in sorted(self.used_exts)
		)
		content_types_xml = (
			'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
			'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
			'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
			'<Default Extension="xml" ContentType="application/xml"/>'
			f"{img_defaults}"
			'<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
			'<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
			'<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
			"</Types>"
		)

		buf = io.BytesIO()
		with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
			zf.writestr("[Content_Types].xml", content_types_xml)
			zf.writestr("_rels/.rels", root_rels_xml)
			zf.writestr("word/document.xml", document_xml)
			zf.writestr("word/styles.xml", styles_xml)
			zf.writestr("word/numbering.xml", numbering_xml)
			zf.writestr("word/_rels/document.xml.rels", doc_rels_xml)
			for fname, raw, _ext in self.media:
				zf.writestr(f"word/media/{fname}", raw)
		return buf.getvalue()


def build_docx_bytes(title, html, meta_line=None, document_name=None, user=None):
	"""Build a standards-compliant OOXML .docx binary from document HTML."""
	return _DocxBuilder(document_name=document_name, user=user).build(title=title, html=html, meta_line=meta_line)
