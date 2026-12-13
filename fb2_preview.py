# -*- coding: utf-8 -*-
"""Лайв-превью редактирования FB2: чистые функции разбора/диффа и панель редактора."""

from __future__ import annotations

import difflib
import io
import re
from pathlib import Path

import customtkinter as ctk
from lxml import etree

from ui_components import (
    ACCENT,
    ACCENT_HOVER,
    BG_CARD,
    BG_SUBTLE,
    BORDER,
    ERR_BG,
    ERR_RED,
    INFO_BG,
    INFO_BLUE,
    NEUTRAL,
    NEUTRAL_HOVER,
    NEUTRAL_TEXT,
    OK_BG,
    OK_GREEN,
    TXT_MAIN,
    TXT_SECOND,
    WARN_AMBER,
    WARN_BG,
    StatusBadge,
)

NS_FB2 = "http://www.gribuser.ru/xml/fictionbook/2.0"
NS_XLINK = "http://www.w3.org/1999/xlink"
F = f"{{{NS_FB2}}}"
L_HREF = f"{{{NS_XLINK}}}href"

BINARY_PLACEHOLDER_PREFIX = "__FB2_BINARY_"
_BINARY_TAG_RE = re.compile(r"(<binary\b[^>]*>)(.*?)(</binary>)", re.DOTALL | re.IGNORECASE)
_XML_DECL_RE = re.compile(r"^\ufeff?\s*<\?xml[^>]*\?>", re.IGNORECASE)


def _lname(tag) -> str:
    if isinstance(tag, str):
        return tag.split("}")[-1].lower()
    return ""


# ---------------------------------------------------------------------------
# Чистые функции: подмена <binary>, валидация XML, метаданные, рендер, дифф
# ---------------------------------------------------------------------------

def strip_binaries_for_editor(xml_text: str) -> tuple[str, dict[str, str]]:
    """Заменяет тяжёлые Base64-блоки <binary> на компактные плейсхолдеры для редактора."""
    bin_map: dict[str, str] = {}
    counter = 0

    def repl(match: re.Match) -> str:
        nonlocal counter
        open_tag, inner, close_tag = match.group(1), match.group(2), match.group(3)
        if inner.strip().startswith(BINARY_PLACEHOLDER_PREFIX):
            return match.group(0)
        key = f"{BINARY_PLACEHOLDER_PREFIX}{counter}__"
        counter += 1
        bin_map[key] = inner
        kb = len(inner.strip()) * 0.75 / 1024.0
        placeholder = f"{key} (base64, {kb:.1f} КБ — сохраняется автоматически)"
        return f"{open_tag}{placeholder}{close_tag}"

    stripped = _BINARY_TAG_RE.sub(repl, xml_text)
    return stripped, bin_map


def restore_binaries_from_editor(editor_xml: str, bin_map: dict[str, str]) -> str:
    """Возвращает исходные Base64-потоки <binary> обратно вместо плейсхолдеров."""
    out = editor_xml
    for key, original_inner in bin_map.items():
        pattern = re.compile(re.escape(key) + r"[^<]*")
        out = pattern.sub(lambda _m, val=original_inner: val, out)
    return out


def validate_fb2_xml(xml_text: str) -> tuple[bool, str, etree._Element | None]:
    """Проверяет XML строго; при ошибке возвращает текст ошибки и дерево recover=True."""
    text = (xml_text or "").strip()
    if not text:
        return False, "Пустой документ XML", None

    # Парсим как UTF-8 байты, приводя encoding в декларации к utf-8 для корректной работы lxml
    normalized = _XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', text, count=1)
    raw_bytes = normalized.encode("utf-8")

    try:
        strict_parser = etree.XMLParser(recover=False, resolve_entities=False)
        root = etree.parse(io.BytesIO(raw_bytes), strict_parser).getroot()
        if root is None:
            return False, "Пустое XML-дерево", None
        return True, "XML валиден", root
    except etree.XMLSyntaxError as exc:
        line, col = getattr(exc, "position", (1, 1)) or (1, 1)
        msg_raw = str(exc).split(", line ")[0].strip()
        if len(msg_raw) > 90:
            msg_raw = msg_raw[:87] + "…"
        err_msg = f"Ошибка XML (стр. {line}, кол. {col}): {msg_raw}"
        try:
            rec_parser = etree.XMLParser(recover=True, resolve_entities=False)
            rec_root = etree.parse(io.BytesIO(raw_bytes), rec_parser).getroot()
        except Exception:
            rec_root = None
        return False, err_msg, rec_root
    except Exception as exc:
        return False, f"Ошибка разбора: {exc}", None


def _find_first_local(root: etree._Element | None, name: str) -> etree._Element | None:
    if root is None:
        return None
    target = name.lower()
    for el in root.iter():
        if _lname(el.tag) == target:
            return el
    return None


def _find_direct_local(parent: etree._Element, name: str) -> etree._Element | None:
    target = name.lower()
    for ch in parent:
        if _lname(ch.tag) == target:
            return ch
    return None


def extract_metadata(root: etree._Element | None) -> dict[str, str]:
    """Извлекает название, имя/фамилию автора и аннотацию из <title-info>."""
    meta = {"title": "", "first_name": "", "last_name": "", "annotation": ""}
    ti = _find_first_local(root, "title-info")
    if ti is None:
        return meta

    bt = _find_direct_local(ti, "book-title")
    if bt is not None:
        meta["title"] = "".join(bt.itertext()).strip()

    au = _find_direct_local(ti, "author")
    if au is not None:
        fn = _find_direct_local(au, "first-name")
        ln = _find_direct_local(au, "last-name")
        meta["first_name"] = "".join(fn.itertext()).strip() if fn is not None else ""
        meta["last_name"] = "".join(ln.itertext()).strip() if ln is not None else ""

    ann = _find_direct_local(ti, "annotation")
    if ann is not None:
        meta["annotation"] = " ".join("".join(ann.itertext()).split())
    return meta


def apply_metadata_to_xml(xml_text: str, title: str, first_name: str, last_name: str) -> str:
    """Обновляет <book-title> и <author> в XML и возвращает отформатированный UTF-8 XML."""
    normalized = _XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', xml_text.strip(), count=1)
    parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
    root = etree.parse(io.BytesIO(normalized.encode("utf-8")), parser).getroot()
    if root is None:
        raise ValueError("Не удалось разобрать XML для обновления метаданных")

    ns_prefix = F if (isinstance(root.tag, str) and root.tag.startswith(F)) else ""

    desc = _find_direct_local(root, "description")
    if desc is None:
        desc = etree.Element(f"{ns_prefix}description")
        root.insert(0, desc)

    ti = _find_direct_local(desc, "title-info")
    if ti is None:
        ti = etree.SubElement(desc, f"{ns_prefix}title-info")

    bt = _find_direct_local(ti, "book-title")
    if bt is None:
        bt = etree.SubElement(ti, f"{ns_prefix}book-title")
    bt.text = title.strip()

    au = _find_direct_local(ti, "author")
    if au is None:
        au = etree.SubElement(ti, f"{ns_prefix}author")

    fn = _find_direct_local(au, "first-name")
    if first_name.strip():
        if fn is None:
            fn = etree.Element(f"{ns_prefix}first-name")
            au.insert(0, fn)
        fn.text = first_name.strip()
    elif fn is not None:
        fn.text = ""

    ln = _find_direct_local(au, "last-name")
    if last_name.strip():
        if ln is None:
            ln = etree.SubElement(au, f"{ns_prefix}last-name")
        ln.text = last_name.strip()
    elif ln is not None:
        ln.text = ""

    out_xml = etree.tostring(
        root.getroottree(),
        encoding="utf-8",
        xml_declaration=True,
        pretty_print=True,
    ).decode("utf-8")
    out_xml = _XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', out_xml, count=1)
    return out_xml


def _emit_inline(el: etree._Element, out: list[tuple[str, tuple[str, ...]]], base_tag: str = "p") -> None:
    """Рекурсивно извлекает инлайн-разметку внутри <p> или <v>."""
    if el.text:
        out.append((el.text, (base_tag,)))
    for ch in el:
        tag = _lname(ch.tag)
        if tag in ("strong", "b"):
            _emit_inline(ch, out, "p_bold")
        elif tag in ("emphasis", "i"):
            _emit_inline(ch, out, "p_italic")
        elif tag == "a":
            _emit_inline(ch, out, "p_link")
        elif tag == "code":
            _emit_inline(ch, out, "p_code")
        elif tag == "image":
            href = ch.get(L_HREF) or ch.get("href") or "изображение"
            out.append((f"[{href.lstrip('#')}]", ("image_badge",)))
        else:
            _emit_inline(ch, out, base_tag)
        if isinstance(ch.tail, str) and ch.tail:
            out.append((ch.tail, (base_tag,)))


def _walk_fb2_container(
    container: etree._Element,
    out: list[tuple[str, tuple[str, ...]]],
    depth: int = 0,
) -> None:
    for ch in container:
        tag = _lname(ch.tag)
        if tag == "section":
            _walk_fb2_container(ch, out, depth + 1)
        elif tag == "title":
            h_tag = "h1" if depth <= 1 else ("h2" if depth == 2 else "h3")
            ps = [p for p in ch if _lname(p.tag) == "p"]
            if ps:
                for p in ps:
                    txt = " ".join("".join(p.itertext()).split())
                    if txt:
                        out.append((txt + "\n", (h_tag,)))
            else:
                txt = " ".join("".join(ch.itertext()).split())
                if txt:
                    out.append((txt + "\n", (h_tag,)))
        elif tag == "subtitle":
            txt = " ".join("".join(ch.itertext()).split())
            if txt:
                out.append((txt + "\n", ("h3",)))
        elif tag in ("epigraph", "cite"):
            for sub in ch:
                st = _lname(sub.tag)
                if st in ("p", "text-author"):
                    txt = " ".join("".join(sub.itertext()).split())
                    if txt:
                        out.append((txt + "\n", ("cite",)))
        elif tag == "poem":
            for stz in ch:
                st_name = _lname(stz.tag)
                if st_name == "stanza":
                    for v in stz:
                        if _lname(v.tag) == "v":
                            txt = " ".join("".join(v.itertext()).split())
                            if txt:
                                out.append((txt + "\n", ("cite",)))
                    out.append(("\n", ("spacer",)))
                elif st_name == "title":
                    txt = " ".join("".join(stz.itertext()).split())
                    if txt:
                        out.append((txt + "\n", ("h3",)))
        elif tag == "p":
            _emit_inline(ch, out, "p")
            out.append(("\n", ("p",)))
        elif tag == "empty-line":
            out.append(("\n", ("spacer",)))
        elif tag == "image":
            href = ch.get(L_HREF) or ch.get("href") or "обложка"
            out.append((f"[Иллюстрация: {href.lstrip('#')}]\n", ("image_badge",)))
        elif tag == "note":
            nid = ch.get("id") or ""
            if nid:
                out.append((f"[{nid}] ", ("note_hdr",)))
            _walk_fb2_container(ch, out, depth)


def render_fb2_blocks(root: etree._Element | None) -> list[tuple[str, tuple[str, ...]]]:
    """Преобразует дерево FB2 в список стилизованных фрагментов для ридера."""
    if root is None:
        return [("Невозможно отобразить предпросмотр: XML пуст или повреждён.", ("meta_muted",))]

    out: list[tuple[str, tuple[str, ...]]] = []
    meta = extract_metadata(root)
    if meta["title"]:
        out.append((meta["title"] + "\n", ("book_title",)))
    author_full = " ".join(p for p in (meta["first_name"], meta["last_name"]) if p).strip()
    if author_full:
        out.append((author_full + "\n", ("author",)))
    if meta["annotation"]:
        out.append(("Аннотация\n", ("meta_muted",)))
        out.append((meta["annotation"] + "\n", ("annotation",)))
    if out:
        out.append(("\n", ("spacer",)))

    bodies = [el for el in root if _lname(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _lname(el.tag) == "body"]

    for idx, body in enumerate(bodies):
        bname = (body.get("name") or "").strip().lower()
        if bname == "notes" or idx > 0:
            out.append(("Примечания и сноски\n", ("note_hdr",)))
        _walk_fb2_container(body, out, depth=0)

    if not out:
        out.append(("В книге пока нет содержимого в <body>.", ("meta_muted",)))
    return out


def build_unified_diff(
    before_xml: str,
    after_xml: str,
    filename: str = "book.fb2",
) -> tuple[list[tuple[str, str]], int, int]:
    """Строит построчный unified-diff с тегами подсветки и счётчиками +/-."""
    before_norm = (before_xml or "").replace("\r\n", "\n")
    after_norm = (after_xml or "").replace("\r\n", "\n")
    if before_norm == after_norm:
        return [("Изменений нет — текст совпадает с исходным.", "meta_muted")], 0, 0

    diff_lines = list(
        difflib.unified_diff(
            before_norm.splitlines(),
            after_norm.splitlines(),
            fromfile=f"До: {filename}",
            tofile=f"После: {filename}",
            n=2,
            lineterm="",
        )
    )
    tagged: list[tuple[str, str]] = []
    added = 0
    removed = 0
    for line in diff_lines:
        if line.startswith("---") or line.startswith("+++"):
            tagged.append((line, "diff_hdr"))
        elif line.startswith("@@"):
            tagged.append((line, "diff_hunk"))
        elif line.startswith("+"):
            added += 1
            tagged.append((line, "diff_add"))
        elif line.startswith("-"):
            removed += 1
            tagged.append((line, "diff_del"))
        else:
            tagged.append((line, "diff_ctx"))
    return tagged, added, removed


# ---------------------------------------------------------------------------
# Интерактивный виджет LivePreviewPanel
# ---------------------------------------------------------------------------

class LivePreviewPanel(ctk.CTkFrame):
    """Панель лайв-редактирования FB2: редактор XML + живой ридер + метаданные + дифф."""

    def __init__(self, master, on_saved=None, on_open_folder=None, on_log=None, **kw):
        super().__init__(master, fg_color="transparent", **kw)
        self._on_saved = on_saved
        self._on_open_folder = on_open_folder
        self._on_log = on_log or (lambda _msg: None)

        self._file_path: str | None = None
        self._save_target: str | None = None
        self._original_full_xml: str = ""
        self._baseline_editor_xml: str = ""
        self._loaded_editor_xml: str = ""
        self._bin_map: dict[str, str] = {}
        self._dirty: bool = False
        self._view_mode: str = "Раздельно"
        self._last_root: etree._Element | None = None

        self._debounce_id: str | None = None
        self._flash_id: str | None = None
        self._stopped: bool = False
        self.var_follow_edits = ctk.BooleanVar(value=True)
        self._feed_expanded: bool = False
        self._feed_items: list = []

        self.grid_rowconfigure(2, weight=1)
        self.grid_rowconfigure(3, weight=0)
        self.grid_columnconfigure(0, weight=1)

        self._build_toolbar()
        self._build_metadata_bar()
        self._build_workspace()
        self._build_activity_feed()
        self._configure_reader_tags()
        self.set_view_mode("Раздельно")

    # -- построение интерфейса ----------------------------------------------

    def _build_toolbar(self) -> None:
        bar = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
        )
        bar.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 6))
        bar.grid_columnconfigure(1, weight=1)

        left_info = ctk.CTkFrame(bar, fg_color="transparent")
        left_info.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(8, 4))

        self.file_lbl = ctk.CTkLabel(
            left_info,
            text="Выберите или добавьте книгу для предпросмотра",
            text_color=TXT_MAIN,
            font=("Segoe UI", 12, "bold"),
            anchor="w",
        )
        self.file_lbl.pack(side="left", padx=(0, 8))

        self.stage_chip = ctk.CTkLabel(
            left_info,
            text="Пусто",
            fg_color=NEUTRAL,
            text_color=TXT_SECOND,
            corner_radius=999,
            font=("Segoe UI", 10, "bold"),
            padx=10,
            height=22,
        )
        self.stage_chip.pack(side="left", padx=(0, 8))

        self.validation_badge = StatusBadge(left_info, text="Ожидание файла", state="idle")
        self.validation_badge.pack(side="left", padx=(0, 8))

        self.diff_badge = ctk.CTkLabel(
            left_info,
            text="",
            text_color=TXT_SECOND,
            font=("Consolas", 11, "bold"),
        )
        self.diff_badge.pack(side="left")

        controls = ctk.CTkFrame(bar, fg_color="transparent")
        controls.grid(row=1, column=0, columnspan=2, sticky="ew", padx=12, pady=(2, 8))
        controls.grid_columnconfigure(1, weight=1)

        self.mode_switch = ctk.CTkSegmentedButton(
            controls,
            values=["Раздельно", "Книга", "XML", "Дифф"],
            command=self.set_view_mode,
            fg_color=BG_SUBTLE,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=NEUTRAL,
            unselected_hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            font=("Segoe UI", 11, "bold"),
            height=30,
        )
        self.mode_switch.set("Раздельно")
        self.mode_switch.grid(row=0, column=0, sticky="w")
        self._restyle_segmented()

        self.follow_edits_cb = ctk.CTkCheckBox(
            controls,
            text="Следить за правками",
            variable=self.var_follow_edits,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            checkmark_color="#FFFFFF",
            border_color=BORDER,
            text_color=TXT_SECOND,
            font=("Segoe UI", 11),
            checkbox_width=18,
            checkbox_height=18,
        )
        self.follow_edits_cb.grid(row=0, column=1, padx=(10, 10), sticky="w")

        btns = ctk.CTkFrame(controls, fg_color="transparent")
        btns.grid(row=0, column=2, sticky="e")

        self.revert_btn = ctk.CTkButton(
            btns,
            text="Сбросить",
            width=86,
            height=30,
            fg_color=NEUTRAL,
            hover_color=NEUTRAL_HOVER,
            text_color=NEUTRAL_TEXT,
            corner_radius=6,
            font=("Segoe UI", 11),
            command=self.revert_changes,
        )
        self.revert_btn.pack(side="left", padx=(0, 6))

        self.save_btn = ctk.CTkButton(
            btns,
            text="Сохранить",
            width=102,
            height=30,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            corner_radius=6,
            font=("Segoe UI", 11, "bold"),
            command=self._handle_save_click,
        )
        self.save_btn.pack(side="left", padx=(0, 6))

        self.folder_btn = ctk.CTkButton(
            btns,
            text="Папка",
            width=74,
            height=30,
            fg_color="#FFFFFF",
            hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            border_width=1,
            border_color=BORDER,
            corner_radius=6,
            font=("Segoe UI", 11),
            command=self._handle_open_folder,
        )
        self.folder_btn.pack(side="left")

    def _restyle_segmented(self) -> None:
        """Красит активную кнопку режима белым текстом, а неактивные — тёмным."""
        try:
            for val, btn in self.mode_switch._buttons_dict.items():
                is_sel = val == self.mode_switch.get()
                btn.configure(text_color="#FFFFFF" if is_sel else TXT_MAIN)
        except Exception:
            pass

    def _build_metadata_bar(self) -> None:
        meta = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
        )
        meta.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 6))
        meta.grid_columnconfigure(1, weight=2)
        meta.grid_columnconfigure(3, weight=1)
        meta.grid_columnconfigure(5, weight=1)

        ctk.CTkLabel(meta, text="Название", text_color=TXT_SECOND, font=("Segoe UI", 11)).grid(
            row=0, column=0, padx=(12, 6), pady=8
        )
        self.meta_title_entry = ctk.CTkEntry(
            meta,
            height=30,
            fg_color="#FFFFFF",
            border_color=BORDER,
            text_color=TXT_MAIN,
            font=("Segoe UI", 12),
            placeholder_text="Название книги",
        )
        self.meta_title_entry.grid(row=0, column=1, sticky="ew", padx=(0, 10), pady=8)

        ctk.CTkLabel(meta, text="Имя", text_color=TXT_SECOND, font=("Segoe UI", 11)).grid(
            row=0, column=2, padx=(0, 6), pady=8
        )
        self.meta_first_entry = ctk.CTkEntry(
            meta,
            height=30,
            fg_color="#FFFFFF",
            border_color=BORDER,
            text_color=TXT_MAIN,
            font=("Segoe UI", 12),
            placeholder_text="Имя",
        )
        self.meta_first_entry.grid(row=0, column=3, sticky="ew", padx=(0, 10), pady=8)

        ctk.CTkLabel(meta, text="Фамилия", text_color=TXT_SECOND, font=("Segoe UI", 11)).grid(
            row=0, column=4, padx=(0, 6), pady=8
        )
        self.meta_last_entry = ctk.CTkEntry(
            meta,
            height=30,
            fg_color="#FFFFFF",
            border_color=BORDER,
            text_color=TXT_MAIN,
            font=("Segoe UI", 12),
            placeholder_text="Фамилия",
        )
        self.meta_last_entry.grid(row=0, column=5, sticky="ew", padx=(0, 10), pady=8)

        self.meta_apply_btn = ctk.CTkButton(
            meta,
            text="Применить",
            width=92,
            height=30,
            fg_color=NEUTRAL,
            hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            corner_radius=6,
            font=("Segoe UI", 11, "bold"),
            command=self._apply_metadata_clicked,
        )
        self.meta_apply_btn.grid(row=0, column=6, padx=(0, 12), pady=8)

        for entry in (self.meta_title_entry, self.meta_first_entry, self.meta_last_entry):
            entry.bind("<Return>", lambda _e: self._apply_metadata_clicked())

    def _build_workspace(self) -> None:
        self.workspace = ctk.CTkFrame(self, fg_color="transparent")
        self.workspace.grid(row=2, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.workspace.grid_rowconfigure(0, weight=1)

        # Левая панель — редактируемый XML
        self.xml_pane = ctk.CTkFrame(
            self.workspace,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
        )
        self.xml_pane.grid_rowconfigure(1, weight=1)
        self.xml_pane.grid_columnconfigure(0, weight=1)

        xml_hdr = ctk.CTkFrame(self.xml_pane, fg_color="transparent")
        xml_hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        xml_hdr.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            xml_hdr,
            text="РЕДАКТОР XML (ЖИВОЙ)",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, sticky="w")
        self.xml_info_lbl = ctk.CTkLabel(
            xml_hdr,
            text="0 строк",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10),
        )
        self.xml_info_lbl.grid(row=0, column=1, sticky="e")

        self.xml_editor = ctk.CTkTextbox(
            self.xml_pane,
            fg_color="#FFFFFF",
            text_color=TXT_MAIN,
            border_width=0,
            corner_radius=8,
            font=("Consolas", 12),
            wrap="none",
        )
        self.xml_editor.grid(row=1, column=0, sticky="nsew", padx=6, pady=(0, 6))
        self.xml_editor._textbox.bind("<KeyRelease>", self._on_editor_key_release)

        # Правая панель — стилизованный предпросмотр книги / дифф
        self.reader_pane = ctk.CTkFrame(
            self.workspace,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
        )
        self.reader_pane.grid_rowconfigure(1, weight=1)
        self.reader_pane.grid_columnconfigure(0, weight=1)

        rdr_hdr = ctk.CTkFrame(self.reader_pane, fg_color="transparent")
        rdr_hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        rdr_hdr.grid_columnconfigure(0, weight=1)
        self.reader_title_lbl = ctk.CTkLabel(
            rdr_hdr,
            text="ПРЕДПРОСМОТР КНИГИ",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        )
        self.reader_title_lbl.grid(row=0, column=0, sticky="w")

        self.reader_view = ctk.CTkTextbox(
            self.reader_pane,
            fg_color="#FFFFFF",
            text_color=TXT_MAIN,
            border_width=0,
            corner_radius=8,
            font=("Georgia", 12),
            wrap="word",
        )
        self.reader_view.configure(state="disabled")
        self.reader_view.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 6))

    def _build_activity_feed(self) -> None:
        self.feed_card = ctk.CTkFrame(
            self,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
        )
        self.feed_card.grid(row=3, column=0, sticky="ew", padx=10, pady=(0, 8))
        self.feed_card.grid_columnconfigure(1, weight=1)

        hdr = ctk.CTkFrame(self.feed_card, fg_color="transparent")
        hdr.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=5)
        hdr.grid_columnconfigure(1, weight=1)

        self.feed_toggle_btn = ctk.CTkButton(
            hdr,
            text="▸ Ход работы (0)",
            width=145,
            height=24,
            fg_color=BG_SUBTLE,
            hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            corner_radius=6,
            font=("Segoe UI", 10, "bold"),
            anchor="w",
            command=self.toggle_activity_feed,
        )
        self.feed_toggle_btn.grid(row=0, column=0, sticky="w")

        self.feed_hint_lbl = ctk.CTkLabel(
            hdr,
            text="Нажмите на событие во время работы, чтобы перейти к правке",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10),
            anchor="e",
        )
        self.feed_hint_lbl.grid(row=0, column=1, sticky="e", padx=(8, 2))

        self.feed_frame = ctk.CTkScrollableFrame(
            self.feed_card,
            fg_color="#FFFFFF",
            height=96,
            corner_radius=6,
        )

    def toggle_activity_feed(self, expand: bool | None = None) -> None:
        target = (not self._feed_expanded) if expand is None else bool(expand)
        self._feed_expanded = target
        if target:
            self.feed_frame.grid(row=1, column=0, columnspan=2, sticky="ew", padx=8, pady=(0, 6))
        else:
            self.feed_frame.grid_forget()
        arrow = "▾" if self._feed_expanded else "▸"
        self.feed_toggle_btn.configure(text=f"{arrow} Ход работы ({len(self._feed_items)})")

    def clear_activity(self) -> None:
        for w in list(self._feed_items):
            try:
                w.destroy()
            except Exception:
                pass
        self._feed_items.clear()
        arrow = "▾" if self._feed_expanded else "▸"
        self.feed_toggle_btn.configure(text=f"{arrow} Ход работы (0)")
        self.feed_hint_lbl.configure(text="Ожидание событий…")

    def set_activity_hint(self, text: str) -> None:
        self.feed_hint_lbl.configure(text=text)

    def push_activity(self, kind: str, summary: str, search_text: str = "") -> None:
        if not self._feed_expanded and len(self._feed_items) == 0:
            self.toggle_activity_feed(expand=True)
        if len(self._feed_items) >= 60:
            oldest = self._feed_items.pop(0)
            try:
                oldest.destroy()
            except Exception:
                pass

        if kind in ("heading", "ocr", "metadata", "link"):
            fg, txt_c, prefix = OK_BG, OK_GREEN, "✓"
        elif kind == "batch":
            fg, txt_c, prefix = INFO_BG, INFO_BLUE, "⏳"
        elif kind == "warn":
            fg, txt_c, prefix = WARN_BG, WARN_AMBER, "!"
        else:
            fg, txt_c, prefix = BG_SUBTLE, TXT_MAIN, "•"

        row_btn = ctk.CTkButton(
            self.feed_frame,
            text=f" {prefix} {summary}",
            height=24,
            fg_color=fg,
            hover_color=NEUTRAL_HOVER,
            text_color=txt_c,
            corner_radius=6,
            font=("Segoe UI", 10),
            anchor="w",
            command=(lambda st=search_text: self.highlight_and_scroll(st, force_scroll=True))
            if search_text
            else None,
        )
        row_btn.pack(fill="x", padx=4, pady=2)
        self._feed_items.append(row_btn)
        arrow = "▾" if self._feed_expanded else "▸"
        self.feed_toggle_btn.configure(text=f"{arrow} Ход работы ({len(self._feed_items)})")
        try:
            self.feed_frame._parent_canvas.yview_moveto(1.0)
        except Exception:
            pass

    def _configure_reader_tags(self) -> None:
        tb = self.reader_view._textbox
        tb.tag_configure("book_title", font=("Georgia", 18, "bold"), foreground=TXT_MAIN, spacing1=4, spacing3=4)
        tb.tag_configure("author", font=("Segoe UI", 12, "italic"), foreground=TXT_SECOND, spacing3=10)
        tb.tag_configure("meta_muted", font=("Segoe UI", 11), foreground=TXT_SECOND, spacing1=4, spacing3=4)
        tb.tag_configure("annotation", font=("Georgia", 11, "italic"), foreground="#3F4450", lmargin1=14, lmargin2=14, spacing3=8)
        tb.tag_configure("h1", font=("Georgia", 15, "bold"), foreground=TXT_MAIN, spacing1=14, spacing3=6)
        tb.tag_configure("h2", font=("Georgia", 13, "bold"), foreground="#1E2026", spacing1=10, spacing3=4)
        tb.tag_configure("h3", font=("Georgia", 12, "bold"), foreground="#2E323B", spacing1=8, spacing3=3)
        tb.tag_configure("p", font=("Georgia", 12), foreground="#181A20", lmargin1=14, lmargin2=0, spacing1=2, spacing3=5)
        tb.tag_configure("p_bold", font=("Georgia", 12, "bold"), foreground=TXT_MAIN)
        tb.tag_configure("p_italic", font=("Georgia", 12, "italic"), foreground="#181A20")
        tb.tag_configure("p_link", font=("Georgia", 12, "underline"), foreground="#1D4ED8")
        tb.tag_configure("p_code", font=("Consolas", 11), foreground=TXT_MAIN, background=BG_SUBTLE)
        tb.tag_configure("cite", font=("Georgia", 11, "italic"), foreground="#4B5563", lmargin1=22, lmargin2=22, spacing3=4)
        tb.tag_configure("image_badge", font=("Segoe UI", 10, "bold"), foreground="#4B5563", background=NEUTRAL)
        tb.tag_configure("note_hdr", font=("Segoe UI", 11, "bold"), foreground=TXT_MAIN, spacing1=12, spacing3=4)
        tb.tag_configure("spacer", font=("Georgia", 6))
        tb.tag_configure("live_highlight", background="#DCFCE7")
        self.xml_editor._textbox.tag_configure("live_highlight", background="#FEF9C3")

        tb.tag_configure("diff_hdr", font=("Consolas", 11, "bold"), foreground=TXT_MAIN, background=BG_SUBTLE)
        tb.tag_configure("diff_hunk", font=("Consolas", 11, "bold"), foreground="#1D4ED8", background="#EFF6FF")
        tb.tag_configure("diff_add", font=("Consolas", 11), foreground="#14532D", background=OK_BG)
        tb.tag_configure("diff_del", font=("Consolas", 11), foreground="#7F1D1D", background=ERR_BG)
        tb.tag_configure("diff_ctx", font=("Consolas", 11), foreground="#4B5563", background="#FFFFFF")

    def highlight_and_scroll(self, search_text: str, force_scroll: bool = False) -> bool:
        """Подсвечивает изменённый фрагмент в книге/XML и прокручивает к нему."""
        tb_r = self.reader_view._textbox
        tb_x = self.xml_editor._textbox
        tb_r.tag_remove("live_highlight", "1.0", "end")
        tb_x.tag_remove("live_highlight", "1.0", "end")

        needle_full = " ".join((search_text or "").split())
        if not needle_full:
            return False

        found = False
        should_scroll = force_scroll or bool(self.var_follow_edits.get())
        for tb in (tb_r, tb_x):
            pos = ""
            for limit in (55, 25):
                sub = needle_full[:limit]
                if not sub:
                    continue
                pos = tb.search(sub, "1.0", stopindex="end", nocase=True)
                if pos:
                    break
            if pos:
                found = True
                tb.tag_add("live_highlight", f"{pos} linestart", f"{pos} lineend")
                tb.tag_raise("live_highlight")
                if should_scroll:
                    tb.see(pos)
        return found

    # -- публичный API ------------------------------------------------------

    def load_document(
        self,
        path: str,
        xml_text: str,
        *,
        original_xml: str | None = None,
        stage: str = "Исходник",
        save_target: str | None = None,
    ) -> None:
        """Загружает FB2 XML в панель лайв-редактирования."""
        self._file_path = str(path)
        self._save_target = str(save_target or path)
        self._original_full_xml = original_xml if original_xml is not None else xml_text

        stripped_base, _ = strip_binaries_for_editor(self._original_full_xml)
        stripped_cur, bin_map = strip_binaries_for_editor(xml_text)

        self._baseline_editor_xml = stripped_base
        self._loaded_editor_xml = stripped_cur
        self._bin_map = bin_map
        self._dirty = False

        self.file_lbl.configure(text=Path(path).name)
        self._set_stage_chip(stage)
        self._set_editor_text(stripped_cur)
        self.refresh_now(sync_meta=True)

    def update_live_stage(
        self,
        xml_text: str,
        stage: str,
        stats: dict | None = None,
        highlight_text: str = "",
    ) -> None:
        """Обновляет превью в реальном времени по мере выполнения этапов конвейера."""
        if self._dirty:
            self._set_stage_chip(f"{stage} (есть ручные правки)")
            return
        if stats and stats.get("fixed_path"):
            self._save_target = str(stats["fixed_path"])
        stripped_cur, bin_map = strip_binaries_for_editor(xml_text)
        self._loaded_editor_xml = stripped_cur
        self._bin_map = bin_map
        self._set_stage_chip(stage)
        self._set_editor_text(stripped_cur)
        self.refresh_now(sync_meta=True)
        if highlight_text:
            self.highlight_and_scroll(highlight_text)

    def set_view_mode(self, mode: str) -> None:
        """Переключает режим: Раздельно / Книга / XML / Дифф."""
        self._view_mode = mode
        if self.mode_switch.get() != mode:
            self.mode_switch.set(mode)
        self._restyle_segmented()

        self.xml_pane.grid_forget()
        self.reader_pane.grid_forget()
        self.workspace.grid_columnconfigure(0, weight=0, uniform="")
        self.workspace.grid_columnconfigure(1, weight=0, uniform="")

        if mode == "Раздельно":
            self.workspace.grid_columnconfigure(0, weight=1, uniform="split")
            self.workspace.grid_columnconfigure(1, weight=1, uniform="split")
            self.xml_pane.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
            self.reader_pane.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
            self.reader_title_lbl.configure(text="ПРЕДПРОСМОТР КНИГИ")
        elif mode == "XML":
            self.workspace.grid_columnconfigure(0, weight=1)
            self.xml_pane.grid(row=0, column=0, sticky="nsew")
        else:
            self.workspace.grid_columnconfigure(0, weight=1)
            self.reader_pane.grid(row=0, column=0, sticky="nsew")
            self.reader_title_lbl.configure(
                text="ИЗМЕНЕНИЯ (DIFF)" if mode == "Дифф" else "ПРЕДПРОСМОТР КНИГИ"
            )
        self._render_right_pane()

    def get_editor_xml(self) -> str:
        return self.xml_editor.get("1.0", "end-1c")

    def get_full_xml(self) -> str:
        """Возвращает полный XML с восстановленными <binary>-данными."""
        return restore_binaries_from_editor(self.get_editor_xml(), self._bin_map)

    def refresh_now(self, sync_meta: bool = False) -> None:
        """Немедленно валидирует XML из редактора и обновляет правую панель."""
        ed_xml = self.get_editor_xml()
        lines = ed_xml.count("\n") + 1 if ed_xml else 0
        self.xml_info_lbl.configure(text=f"{lines} строк • {len(ed_xml)} симв.")

        if not ed_xml.strip():
            self._last_root = None
            self.validation_badge.set_status("Ожидание файла", "idle")
            self.diff_badge.configure(text="")
            self._render_right_pane()
            return

        ok, msg, root = validate_fb2_xml(ed_xml)
        self._last_root = root
        self.validation_badge.set_status(msg, "ok" if ok else "error")

        if sync_meta and root is not None:
            meta = extract_metadata(root)
            self._set_entry(self.meta_title_entry, meta["title"])
            self._set_entry(self.meta_first_entry, meta["first_name"])
            self._set_entry(self.meta_last_entry, meta["last_name"])

        _, added, removed = build_unified_diff(
            self._baseline_editor_xml,
            ed_xml,
            Path(self._file_path).name if self._file_path else "book.fb2",
        )
        if added or removed:
            self.diff_badge.configure(text=f"+{added} / -{removed}", text_color=TXT_MAIN)
        else:
            self.diff_badge.configure(text="", text_color=TXT_SECOND)

        self._render_right_pane()

    def revert_changes(self) -> None:
        """Отменяет несохранённые ручные правки в редакторе."""
        if not self._file_path:
            return
        self._dirty = False
        self._set_editor_text(self._loaded_editor_xml)
        self._set_stage_chip("Сброшено")
        self.refresh_now(sync_meta=True)

    def save_changes(self) -> tuple[bool, str]:
        """Валидирует XML, восстанавливает <binary> и сохраняет файл на диск."""
        if not self._file_path:
            return False, "Файл не выбран"

        full_xml = self.get_full_xml()
        ok, msg, root = validate_fb2_xml(full_xml)
        if not ok:
            self.validation_badge.set_status(msg, "error")
            self._on_log(f"[WARNING] Сохранение отменено: {msg}")
            return False, msg

        target = Path(self._save_target or self._file_path)
        if target.suffix.lower() != ".fb2":
            target = target.with_name(f"{target.stem}_fixed.fb2")
            self._save_target = str(target)

        try:
            target.write_bytes(full_xml.encode("utf-8"))
        except OSError as exc:
            err = f"Ошибка записи: {exc}"
            self._on_log(f"[ERROR] {err}")
            return False, err

        self._original_full_xml = full_xml
        self._baseline_editor_xml = self.get_editor_xml()
        self._loaded_editor_xml = self._baseline_editor_xml
        self._dirty = False
        self._set_stage_chip("Сохранено")
        self.refresh_now(sync_meta=False)
        self._flash_save_btn()
        self._on_log(f"[INFO] Правки сохранены из лайв-превью → {target.name}")
        if self._on_saved:
            try:
                self._on_saved(str(target), full_xml, root)
            except Exception:
                pass
        return True, str(target)

    def stop(self) -> None:
        self._stopped = True
        for timer_attr in ("_debounce_id", "_flash_id"):
            tid = getattr(self, timer_attr, None)
            if tid is not None:
                try:
                    self.after_cancel(tid)
                except Exception:
                    pass
                setattr(self, timer_attr, None)
        self.validation_badge.stop()

    # -- внутренние обработчики ---------------------------------------------

    @staticmethod
    def _set_entry(entry: ctk.CTkEntry, value: str) -> None:
        entry.delete(0, "end")
        if value:
            entry.insert(0, value)

    def _set_editor_text(self, text: str) -> None:
        self.xml_editor.delete("1.0", "end")
        if text:
            self.xml_editor.insert("1.0", text)

    def _set_stage_chip(self, text: str) -> None:
        if "Готово" in text or "Сохранено" in text:
            self.stage_chip.configure(text=text, fg_color=OK_BG, text_color=OK_GREEN)
        elif "Изменён" in text:
            self.stage_chip.configure(text=text, fg_color="#FEF6E7", text_color="#B45309")
        elif "В работе" in text:
            self.stage_chip.configure(text=text, fg_color=ACCENT, text_color="#FFFFFF")
        else:
            self.stage_chip.configure(text=text, fg_color=NEUTRAL, text_color=TXT_SECOND)

    def _on_editor_key_release(self, _event=None) -> None:
        if self._stopped or not self._file_path:
            return
        cur = self.get_editor_xml()
        dirty_now = cur != self._loaded_editor_xml
        if dirty_now != self._dirty:
            self._dirty = dirty_now
            self._set_stage_chip("Изменён*" if dirty_now else "Готово")
        if self._debounce_id is not None:
            try:
                self.after_cancel(self._debounce_id)
            except Exception:
                pass
        try:
            self._debounce_id = self.after(160, self._debounced_refresh)
        except Exception:
            self._debounce_id = None

    def _debounced_refresh(self) -> None:
        self._debounce_id = None
        if not self._stopped:
            self.refresh_now(sync_meta=False)

    def _apply_metadata_clicked(self) -> None:
        ed_xml = self.get_editor_xml()
        if not ed_xml.strip():
            return
        try:
            updated = apply_metadata_to_xml(
                ed_xml,
                self.meta_title_entry.get(),
                self.meta_first_entry.get(),
                self.meta_last_entry.get(),
            )
        except Exception as exc:
            self.validation_badge.set_status(f"Ошибка метаданных: {exc}", "error")
            return
        self._dirty = updated != self._loaded_editor_xml
        self._set_editor_text(updated)
        self._set_stage_chip("Изменён*" if self._dirty else "Готово")
        self.refresh_now(sync_meta=False)

    def _render_right_pane(self) -> None:
        if self._view_mode == "XML":
            return
        tb = self.reader_view._textbox
        self.reader_view.configure(state="normal")
        self.reader_view.delete("1.0", "end")

        if self._view_mode == "Дифф":
            self.reader_view.configure(wrap="none")
            fname = Path(self._file_path).name if self._file_path else "book.fb2"
            lines, _, _ = build_unified_diff(
                self._baseline_editor_xml,
                self.get_editor_xml(),
                fname,
            )
            for line, tag in lines:
                tb.insert("end", line + "\n", (tag,))
        else:
            self.reader_view.configure(wrap="word")
            if not self.get_editor_xml().strip():
                tb.insert("end", "Добавьте книгу (.fb2, .fb2.zip, .epub, .docx, .txt, .html, .rtf) и выберите её в очереди.", ("meta_muted",))
            else:
                for text, tags in render_fb2_blocks(self._last_root):
                    tb.insert("end", text, tags)
        self.reader_view.configure(state="disabled")

    def _handle_save_click(self) -> None:
        self.save_changes()

    def _handle_open_folder(self) -> None:
        if self._on_open_folder:
            self._on_open_folder(self._save_target or self._file_path)

    def _flash_save_btn(self) -> None:
        if self._stopped:
            return
        if self._flash_id is not None:
            try:
                self.after_cancel(self._flash_id)
            except Exception:
                pass
        try:
            self.save_btn.configure(fg_color=OK_GREEN, hover_color=OK_GREEN, text="Сохранено ✓")
            self._flash_id = self.after(1400, self._reset_save_btn)
        except Exception:
            pass

    def _reset_save_btn(self) -> None:
        self._flash_id = None
        if self._stopped:
            return
        try:
            if self.winfo_exists():
                self.save_btn.configure(
                    fg_color=ACCENT,
                    hover_color=ACCENT_HOVER,
                    text="Сохранить",
                )
        except Exception:
            pass
