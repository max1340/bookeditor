# -*- coding: utf-8 -*-
"""Legacy Tkinter-приложение v1 поверх чистого движка app.core.formats.fb2.

Движок, конвертеры и константы переехали в ядро; здесь остались окно,
лайв-превью и алиасы прежних имён для полной совместимости импортов.
"""

from __future__ import annotations

import io
import json
import logging
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from tkinter import filedialog
from urllib.parse import urlsplit, urlunsplit

_studio = Path(__file__).resolve().parent / "studio_v2"
if str(_studio) not in sys.path:
    sys.path.insert(0, str(_studio))

from app.core.formats import fb2 as _pure  # noqa: E402

globals().update({k: v for k, v in vars(_pure).items() if not k.startswith("__")})

import charset_normalizer  # noqa: E402
import customtkinter as ctk  # noqa: E402
from lxml import etree, html as lxml_html  # noqa: E402
from openai import (  # noqa: E402
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    OpenAI,
    PermissionDeniedError,
)

from fb2_preview import LivePreviewPanel  # noqa: E402
from ui_components import (  # noqa: E402
    ACCENT,
    ACCENT_HOVER,
    BG_CARD,
    BG_MAIN,
    BG_SUBTLE,
    BORDER,
    BORDER_ACTIVE,
    DEFAULT_BASE_URL,
    ERR_BG,
    ERR_RED,
    INK_CHIP,
    NEUTRAL,
    NEUTRAL_HOVER,
    NEUTRAL_TEXT,
    OK_BG,
    OK_GREEN,
    SERVER_PRESETS,
    TXT_MAIN,
    TXT_SECOND,
    AnimatedProgressBar,
    AnimatedStatCard,
    GlobalProgressBanner,
    SettingsStore,
    StatusBadge,
    install_clipboard_support,
)


# ---------------------------------------------------------------------------
# Слой 3. FB2RepairApp — графический интерфейс (customtkinter)
# ---------------------------------------------------------------------------

class FB2RepairApp(ctk.CTk):
    """Окно 1280x820 в обновлённой монохромной палитре с лайв-превью и анимациями."""

    def __init__(self, config_path: Path | None = DEFAULT_CONFIG_PATH):
        super().__init__()
        ctk.set_appearance_mode("light")
        self.title("FB2 Repair Studio — починка и редактирование FictionBook 2.0")
        self.geometry("1280x820")
        self.minsize(1060, 700)
        self.configure(fg_color=BG_MAIN)

        candidates = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "app_icon.ico")
        candidates.append(get_app_dir() / "app_icon.ico")
        for ico in candidates:
            if ico.is_file():
                try:
                    self.iconbitmap(str(ico))
                    break
                except Exception:
                    pass

        self._settings_store = SettingsStore(config_path)
        cfg = self._settings_store.load()

        # -- состояние и привязки ------------------------------------------------
        self.queue: list[dict] = []
        self.stop_event = threading.Event()
        self.running = False
        self.preview_item: dict | None = None
        self._selected_item: dict | None = None
        self._key_visible = False
        self._stat_cards: dict[str, AnimatedStatCard] = {}

        self.var_ai_on = ctk.BooleanVar(value=bool(cfg.get("use_ai", True)))
        self.var_fix_encoding = ctk.BooleanVar(value=True)
        self.var_fix_structure = ctk.BooleanVar(value=True)
        self.var_ai_metadata = ctk.BooleanVar(value=True)
        self.var_ai_headings = ctk.BooleanVar(value=True)
        self.var_ai_ocr = ctk.BooleanVar(value=True)
        self.var_save_mode = ctk.StringVar(value="sidecar")

        self._ui_queue: "queue.Queue" = queue.Queue()
        self._closing = False

        self._build_top_panel(cfg)
        self._build_left_column()
        self._build_right_tabs()
        install_clipboard_support(self)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(25, self._poll_ui)
        self.append_log(
            "Готово к работе. Добавьте книги (.fb2, .fb2.zip, TXT, HTML, EPUB, DOCX, RTF), "
            "при необходимости введите API-ключ для Atomic Chat и нажмите «Обновить» или «Запустить обработку»."
        )

    # -- потокобезопасное обновление UI -------------------------------------

    def _ui(self, fn, *args):
        """Безопасен из любого потока: ставит задачу в потокобезопасную очередь."""
        self._ui_queue.put((fn, args))

    def _poll_ui(self):
        if getattr(self, "_closing", False):
            return
        try:
            while True:
                fn, args = self._ui_queue.get_nowait()
                try:
                    fn(*args)
                except Exception as e:
                    log.warning(f"Ошибка UI-коллбэка: {e}")
        except queue.Empty:
            pass
        try:
            self.after(25, self._poll_ui)
        except Exception:
            pass

    def append_log(self, msg: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"{msg}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def set_progress(self, frac: float):
        clamped = max(0.0, min(1.0, float(frac)))
        self.progress_banner.set_progress(clamped)
        if self.running:
            self.run_btn.configure(text=f"Обработка · {int(round(clamped * 100))}%…")

    def _on_close(self):
        self._closing = True
        self.save_settings()
        self.stop_event.set()
        try:
            self.progress_banner.stop()
            self.status_badge.stop()
            self.live_preview.stop()
            for card in self._stat_cards.values():
                card.stop()
        except Exception:
            pass
        self.destroy()

    # -- хелперы стилей -----------------------------------------------------

    @staticmethod
    def _card(parent, **kw) -> ctk.CTkFrame:
        return ctk.CTkFrame(
            parent,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
            **kw,
        )

    @staticmethod
    def _label(parent, text, size=12, bold=False, color=TXT_MAIN):
        font = ("Segoe UI", size, "bold") if bold else ("Segoe UI", size)
        return ctk.CTkLabel(
            parent,
            text=text,
            text_color=color,
            anchor="w",
            justify="left",
            font=font,
        )

    @staticmethod
    def _btn_primary(parent, text, command=None, width=None):
        kw = {"command": command} if command else {}
        if width:
            kw["width"] = width
        return ctk.CTkButton(
            parent,
            text=text,
            **kw,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            corner_radius=8,
            font=("Segoe UI", 12, "bold"),
            height=34,
            border_width=0,
        )

    @staticmethod
    def _btn_neutral(parent, text, command=None, width=None):
        kw = {"command": command} if command else {}
        if width:
            kw["width"] = width
        return ctk.CTkButton(
            parent,
            text=text,
            **kw,
            fg_color=NEUTRAL,
            hover_color=NEUTRAL_HOVER,
            text_color=NEUTRAL_TEXT,
            corner_radius=8,
            font=("Segoe UI", 12),
            height=34,
            border_width=0,
        )

    @staticmethod
    def _entry(parent, placeholder: str = "", show: str = ""):
        kw = {"show": show} if show else {}
        return ctk.CTkEntry(
            parent,
            fg_color="#FFFFFF",
            text_color=TXT_MAIN,
            border_color=BORDER,
            corner_radius=8,
            font=("Segoe UI", 12),
            height=34,
            placeholder_text=placeholder,
            placeholder_text_color=TXT_SECOND,
            **kw,
        )

    @staticmethod
    def _textbox(parent, mono=False, wrap=None):
        effective_wrap = wrap if wrap is not None else ("none" if mono else "word")
        return ctk.CTkTextbox(
            parent,
            fg_color="#FFFFFF",
            text_color=TXT_MAIN,
            border_width=1,
            border_color=BORDER,
            corner_radius=8,
            font=("Consolas", 12) if mono else ("Segoe UI", 13),
            wrap=effective_wrap,
        )

    # -- верхняя панель подключения к ИИ (Atomic Chat / LM Studio / Ollama) --

    def _build_top_panel(self, cfg: dict):
        top = self._card(self)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=16, pady=(14, 10))
        top.grid_columnconfigure(1, weight=3)
        top.grid_columnconfigure(2, weight=2)

        # Строка 0: адрес сервера, API-ключ, показать/скрыть, пресеты
        ctk.CTkLabel(
            top,
            text="СЕРВЕР ИИ",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, padx=(14, 10), pady=(10, 4), sticky="w")

        self.url_entry = self._entry(top, placeholder="http://127.0.0.1:1337/v1")
        self.url_entry.insert(0, cfg.get("base_url") or DEFAULT_BASE_URL)
        self.url_entry.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=(10, 4))
        self.url_entry.bind("<Return>", lambda _e: self.refresh_models())

        self.api_key_entry = self._entry(
            top,
            placeholder="API-ключ (нужен для Atomic Chat)",
            show="•",
        )
        if cfg.get("api_key"):
            self.api_key_entry.insert(0, str(cfg["api_key"]))
        self.api_key_entry.grid(row=0, column=2, sticky="ew", padx=(0, 6), pady=(10, 4))
        self.api_key_entry.bind("<Return>", lambda _e: self.refresh_models())

        key_btns = ctk.CTkFrame(top, fg_color="transparent")
        key_btns.grid(row=0, column=3, padx=(0, 8), pady=(10, 4))

        self.paste_key_btn = self._btn_neutral(
            key_btns,
            "Вставить",
            command=self.paste_api_key,
            width=74,
        )
        self.paste_key_btn.configure(font=("Segoe UI", 11))
        self.paste_key_btn.pack(side="left", padx=(0, 4))

        self.key_toggle_btn = self._btn_neutral(
            key_btns,
            "Показать",
            command=self.toggle_api_key_visibility,
            width=76,
        )
        self.key_toggle_btn.configure(font=("Segoe UI", 11))
        self.key_toggle_btn.pack(side="left")

        presets_box = ctk.CTkFrame(top, fg_color="transparent")
        presets_box.grid(row=0, column=4, padx=(0, 14), pady=(10, 4), sticky="e")
        self.preset_btns: list[ctk.CTkButton] = []
        for idx, (label, preset_url) in enumerate(SERVER_PRESETS):
            btn = ctk.CTkButton(
                presets_box,
                text=label,
                height=30,
                width=98 if idx == 0 else (106 if idx == 1 else 96),
                fg_color=BG_SUBTLE,
                hover_color=NEUTRAL_HOVER,
                text_color=TXT_MAIN,
                border_width=1,
                border_color=BORDER,
                corner_radius=999,
                font=("Segoe UI", 11),
                command=lambda u=preset_url: self.apply_server_preset(u),
            )
            btn.pack(side="left", padx=(0 if idx == 0 else 4, 0))
            self.preset_btns.append(btn)

        # Строка 1: модель, кнопка Обновить, переключатель ИИ, статус-бейдж
        ctk.CTkLabel(
            top,
            text="МОДЕЛЬ",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=1, column=0, padx=(14, 10), pady=(4, 10), sticky="w")

        saved_model = (cfg.get("model") or "").strip()
        initial_values = [saved_model] if saved_model else ["— модели не загружены —"]
        self.model_menu = ctk.CTkOptionMenu(
            top,
            values=initial_values,
            width=260,
            height=34,
            fg_color=NEUTRAL,
            text_color=TXT_MAIN,
            button_color="#D7DAE2",
            button_hover_color="#C7CBD4",
            dropdown_fg_color="#FFFFFF",
            dropdown_text_color=TXT_MAIN,
            corner_radius=8,
            font=("Segoe UI", 12),
        )
        self.model_menu.set(initial_values[0])
        self.model_menu.grid(row=1, column=1, sticky="ew", padx=(0, 8), pady=(4, 10))

        ctrl_mid = ctk.CTkFrame(top, fg_color="transparent")
        ctrl_mid.grid(row=1, column=2, columnspan=2, sticky="w", padx=(0, 8), pady=(4, 10))

        self.refresh_btn = self._btn_neutral(
            ctrl_mid,
            "Обновить",
            command=self.refresh_models,
            width=108,
        )
        self.refresh_btn.pack(side="left", padx=(0, 14))

        self.ai_switch = ctk.CTkSwitch(
            ctrl_mid,
            text="Локальный ИИ",
            variable=self.var_ai_on,
            progress_color=ACCENT,
            fg_color="#C7CBD2",
            button_color="#FFFFFF",
            button_hover_color="#F3F4F6",
            switch_width=44,
            switch_height=22,
            corner_radius=11,
            border_width=0,
            text_color=TXT_MAIN,
            font=("Segoe UI", 12),
            command=self.save_settings,
        )
        self.ai_switch.pack(side="left")

        self.status_badge = StatusBadge(top, text="Не подключено — режим lxml", state="idle")
        self.status_badge.grid(row=1, column=4, sticky="e", padx=(0, 14), pady=(4, 10))
        self.status_lbl = self.status_badge

    def toggle_api_key_visibility(self):
        self._key_visible = not self._key_visible
        self.api_key_entry.configure(show="" if self._key_visible else "•")
        self.key_toggle_btn.configure(text="Скрыть" if self._key_visible else "Показать")

    def paste_api_key(self) -> bool:
        """Вставляет API-ключ из буфера обмена с очисткой переводов строк и пробелов."""
        try:
            raw = self.clipboard_get()
        except Exception:
            self.append_log("[WARNING] Буфер обмена пуст или не содержит текста")
            return False
        key = (raw or "").replace("\r", "").replace("\n", "").strip()
        if not key:
            self.append_log("[WARNING] Буфер обмена не содержит API-ключа")
            return False
        self.api_key_entry.delete(0, "end")
        self.api_key_entry.insert(0, key)
        self.api_key_entry.configure(show="" if self._key_visible else "•")
        self.api_key_entry.focus_set()
        self.save_settings()
        self.append_log("[INFO] API-ключ вставлен из буфера обмена")
        return True

    def apply_server_preset(self, preset_url: str):
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, preset_url)
        self.save_settings()
        self.refresh_models()

    def save_settings(self):
        chosen = self.model_menu.get() if hasattr(self, "model_menu") else ""
        model_val = "" if chosen.startswith("—") else chosen
        self._settings_store.save({
            "base_url": normalize_base_url(self.url_entry.get()),
            "api_key": self.api_key_entry.get().strip(),
            "model": model_val,
            "use_ai": bool(self.var_ai_on.get()),
        })

    # -- левая колонка: импорт, очередь, настройки -------------------------

    def _build_left_column(self):
        left = ctk.CTkFrame(self, fg_color="transparent")
        left.grid(row=1, column=0, sticky="nsew", padx=(16, 8), pady=(0, 14))
        left.grid_rowconfigure(2, weight=1)
        left.grid_columnconfigure(0, weight=1)

        # карточка импорта
        imp = self._card(left)
        imp.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        for i in range(4):
            imp.grid_columnconfigure(i, weight=1, uniform="imp")
        self._label(imp, "ИМПОРТ И ОЧЕРЕДЬ", size=10, bold=True, color=TXT_SECOND).grid(
            row=0, column=0, columnspan=4, sticky="w", padx=12, pady=(10, 6)
        )
        self._btn_neutral(imp, "Файлы…", command=self.add_files).grid(
            row=1, column=0, sticky="ew", padx=(12, 3), pady=(0, 12)
        )
        self._btn_neutral(imp, "Папка…", command=self.add_folder).grid(
            row=1, column=1, sticky="ew", padx=3, pady=(0, 12)
        )
        self._btn_primary(imp, "Импорт книги…", command=self.import_book).grid(
            row=1, column=2, sticky="ew", padx=3, pady=(0, 12)
        )
        self._btn_neutral(imp, "Очистить", command=self.clear_queue).grid(
            row=1, column=3, sticky="ew", padx=(3, 12), pady=(0, 12)
        )

        # заголовок очереди + счётчик
        qhead = ctk.CTkFrame(left, fg_color="transparent")
        qhead.grid(row=1, column=0, sticky="ew", pady=(2, 4))
        qhead.grid_columnconfigure(0, weight=1)
        self._label(qhead, "ОЧЕРЕДЬ ФАЙЛОВ", size=10, bold=True, color=TXT_SECOND).grid(
            row=0, column=0, sticky="w"
        )
        self.queue_count_lbl = ctk.CTkLabel(
            qhead, text="0 файлов", text_color=TXT_SECOND, font=("Segoe UI", 11)
        )
        self.queue_count_lbl.grid(row=0, column=1, sticky="e", padx=(8, 2))

        # прокручиваемая очередь
        self.queue_frame = ctk.CTkScrollableFrame(
            left,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
        )
        self.queue_frame.grid(row=2, column=0, sticky="nsew", pady=(0, 8))
        self.empty_queue_lbl = ctk.CTkLabel(
            self.queue_frame,
            text="Очередь пуста.\nДобавьте .fb2, .fb2.zip, EPUB, DOCX, TXT, HTML или RTF.",
            text_color=TXT_SECOND,
            font=("Segoe UI", 11),
            justify="center",
            wraplength=340,
        )
        self.empty_queue_lbl.pack(fill="x", padx=16, pady=28)

        # карточка задач (чекбоксы с переносом строк)
        tasks = self._card(left)
        tasks.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        tasks.grid_columnconfigure(0, weight=1)
        self._label(tasks, "ЗАДАЧИ", size=10, bold=True, color=TXT_SECOND).grid(
            row=0, column=0, sticky="w", padx=12, pady=(10, 4)
        )
        checks = (
            ("Исправить кодировку (UTF-8) и удалить управляющие символы", self.var_fix_encoding),
            ("Починить абзацы (<p>, <br/>, вложенность, сноски)", self.var_fix_structure),
            ("ИИ: восстановить пустые метаданные и аннотацию", self.var_ai_metadata),
            ("ИИ: найти скрытые заголовки глав и разбить на <section>", self.var_ai_headings),
            ("ИИ: склеить разорванные при OCR строки", self.var_ai_ocr),
        )
        for r, (text, var) in enumerate(checks, start=1):
            cb = ctk.CTkCheckBox(
                tasks,
                text=text,
                variable=var,
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                checkmark_color="#FFFFFF",
                border_color=BORDER,
                text_color=TXT_MAIN,
                font=("Segoe UI", 12),
            )
            cb.grid(row=r, column=0, sticky="w", padx=12, pady=3)
        ctk.CTkFrame(tasks, fg_color="transparent", height=6).grid(row=len(checks) + 1, column=0)

        # карточка режима сохранения (компактно в 2 колонки)
        save_box = self._card(left)
        save_box.grid(row=4, column=0, sticky="ew", pady=(0, 8))
        save_box.grid_columnconfigure(0, weight=1)
        save_box.grid_columnconfigure(1, weight=1)
        self._label(save_box, "РЕЖИМ СОХРАНЕНИЯ", size=10, bold=True, color=TXT_SECOND).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=12, pady=(10, 4)
        )
        ctk.CTkRadioButton(
            save_box,
            text="Рядом (_fixed.fb2)",
            variable=self.var_save_mode,
            value="sidecar",
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            border_color=BORDER,
            text_color=TXT_MAIN,
            font=("Segoe UI", 12),
        ).grid(row=1, column=0, sticky="w", padx=(12, 4), pady=2)
        ctk.CTkRadioButton(
            save_box,
            text="Перезаписать (.bak)",
            variable=self.var_save_mode,
            value="overwrite",
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            border_color=BORDER,
            text_color=TXT_MAIN,
            font=("Segoe UI", 12),
        ).grid(row=1, column=1, sticky="w", padx=(4, 12), pady=2)
        ctk.CTkLabel(
            save_box,
            text="для импортированных форматов всегда сохраняется рядом",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10),
            anchor="w",
        ).grid(row=2, column=0, columnspan=2, sticky="w", padx=12, pady=(2, 8))

        # кнопки запуска / остановки
        run_box = self._card(left)
        run_box.grid(row=5, column=0, sticky="ew")
        run_box.grid_columnconfigure(0, weight=3)
        run_box.grid_columnconfigure(1, weight=2)
        self.run_btn = self._btn_primary(run_box, "Запустить обработку", command=self.run_processing)
        self.run_btn.configure(height=40)
        self.run_btn.grid(row=0, column=0, sticky="ew", padx=(12, 5), pady=10)
        self.stop_btn = ctk.CTkButton(
            run_box,
            text="Остановить",
            height=40,
            fg_color="#FFFFFF",
            hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            border_width=1,
            border_color=BORDER,
            corner_radius=8,
            font=("Segoe UI", 12),
            state="disabled",
            command=self.stop_processing,
        )
        self.stop_btn.grid(row=0, column=1, sticky="ew", padx=(5, 12), pady=10)

    # -- карточки очереди ---------------------------------------------------

    def _update_queue_count(self):
        n = len(self.queue)
        word = (
            "файлов"
            if n % 10 == 0 or 5 <= n % 10 <= 9 or 11 <= n % 10 <= 14
            else ("файл" if n % 10 == 1 else "файла")
        )
        self.queue_count_lbl.configure(text=f"{n} {word}")
        if hasattr(self, "empty_queue_lbl"):
            if n == 0:
                self.empty_queue_lbl.pack(fill="x", padx=16, pady=28)
            else:
                self.empty_queue_lbl.pack_forget()

    def _highlight_selected_item(self, target_item: dict | None):
        self._selected_item = target_item
        for it in self.queue:
            try:
                if it["card"].winfo_exists():
                    it["card"].configure(
                        border_color=BORDER_ACTIVE if it is target_item else BORDER,
                        border_width=2 if it is target_item else 1,
                    )
            except Exception:
                pass

    def _add_item(self, path_str: str):
        p = Path(path_str)
        if any(item["path"] == str(p) for item in self.queue):
            return None
        card = ctk.CTkFrame(
            self.queue_frame,
            fg_color="#FFFFFF",
            border_width=1,
            border_color=BORDER,
            corner_radius=8,
        )
        card.pack(fill="x", padx=6, pady=3)
        card.grid_columnconfigure(1, weight=1)

        ext_tag = (p.suffix.lstrip(".") or "FILE").upper()[:5]
        fmt_chip = ctk.CTkLabel(
            card,
            text=ext_tag,
            fg_color=BG_SUBTLE,
            text_color=TXT_SECOND,
            corner_radius=6,
            font=("Segoe UI", 9, "bold"),
            width=42,
            height=22,
        )
        fmt_chip.grid(row=0, column=0, padx=(8, 6), pady=(8, 0))

        name_lbl = ctk.CTkLabel(
            card,
            text=p.name,
            text_color=TXT_MAIN,
            anchor="w",
            font=("Segoe UI", 12, "bold"),
        )
        name_lbl.grid(row=0, column=1, sticky="ew", padx=(0, 6), pady=(8, 0))

        prev_btn = ctk.CTkButton(
            card,
            text="Превью",
            width=68,
            fg_color="#FFFFFF",
            hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            border_width=1,
            border_color=BORDER,
            corner_radius=6,
            font=("Segoe UI", 10),
            height=24,
        )
        prev_btn.grid(row=0, column=2, padx=(0, 4), pady=(8, 0))

        status_chip = ctk.CTkLabel(
            card,
            text="Ожидает",
            fg_color=NEUTRAL,
            text_color=TXT_SECOND,
            corner_radius=999,
            font=("Segoe UI", 10, "bold"),
            width=78,
            height=24,
        )
        status_chip.grid(row=0, column=3, padx=(0, 4), pady=(8, 0))

        rm_btn = ctk.CTkButton(
            card,
            text="×",
            width=24,
            height=24,
            fg_color="transparent",
            hover_color=ERR_BG,
            text_color=TXT_SECOND,
            corner_radius=6,
            font=("Segoe UI", 12, "bold"),
        )
        rm_btn.grid(row=0, column=4, padx=(0, 8), pady=(8, 0))

        enc_lbl = ctk.CTkLabel(
            card, text="кодировка: —", text_color=TXT_SECOND, anchor="w", font=("Segoe UI", 11)
        )
        enc_lbl.grid(row=1, column=0, columnspan=5, sticky="ew", padx=10, pady=(2, 0))

        ed_lbl = ctk.CTkLabel(
            card, text="правок: —", text_color=TXT_SECOND, anchor="w", font=("Segoe UI", 11)
        )
        ed_lbl.grid(row=2, column=0, columnspan=5, sticky="ew", padx=10, pady=(0, 8))

        item = {
            "path": str(p),
            "card": card,
            "name_lbl": name_lbl,
            "enc_lbl": enc_lbl,
            "status_chip": status_chip,
            "edits_lbl": ed_lbl,
            "stats": None,
        }
        prev_btn.configure(command=lambda it=item: self.show_preview(it))
        rm_btn.configure(command=lambda it=item: self._remove_item(it))
        for clickable in (card, fmt_chip, name_lbl, enc_lbl, ed_lbl):
            clickable.bind("<Button-1>", lambda _e, it=item: self.open_item_live_preview(it, switch_tab=True))

        self.queue.append(item)
        self._update_queue_count()
        return item

    def _remove_item(self, item: dict):
        if self.running:
            self.append_log("Нельзя удалять элементы во время обработки")
            return
        if item in self.queue:
            self.queue.remove(item)
        try:
            item["card"].destroy()
        except Exception:
            pass
        if self._selected_item is item:
            self._selected_item = None
        if self.preview_item is item:
            self.preview_item = None
        self._update_queue_count()
        self._update_counter_cards()

    def _set_item_status(self, item, text: str):
        """Статус-чипы: Ожидает / В работе… / Готово / Ошибка."""
        try:
            if not item["card"].winfo_exists():
                return
        except Exception:
            return
        chip = item["status_chip"]
        if text == "В работе…":
            chip.configure(text=text, fg_color=INK_CHIP, text_color="#FFFFFF")
        elif text == "Ошибка":
            chip.configure(text=text, fg_color=ERR_BG, text_color=ERR_RED)
        elif text == "Готово":
            chip.configure(text=text, fg_color=OK_BG, text_color=OK_GREEN)
        else:
            chip.configure(text=text, fg_color=NEUTRAL, text_color=TXT_SECOND)

    def _set_item_edits(self, item, stats: dict):
        total = (
            stats.get("paragraphs_fixed", 0)
            + stats.get("headings_found", 0)
            + stats.get("ocr_merged", 0)
            + stats.get("broken_links_removed", 0)
            + stats.get("metadata_restored", 0)
        )
        item["edits_lbl"].configure(
            text=f"правок: {total}   (абзацы {stats.get('paragraphs_fixed', 0)}, "
            f"главы {stats.get('headings_found', 0)}, OCR {stats.get('ocr_merged', 0)}, "
            f"ссылки {stats.get('broken_links_removed', 0)})"
        )

    # -- правая колонка: вкладки «Лог и статистика», «Лайв-превью», «Структура и XML» --

    def _build_right_tabs(self):
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, minsize=412, weight=0)
        self.grid_columnconfigure(1, weight=1)

        right_col = ctk.CTkFrame(self, fg_color="transparent")
        right_col.grid(row=1, column=1, sticky="nsew", padx=(8, 16), pady=(0, 14))
        right_col.grid_rowconfigure(1, weight=1)
        right_col.grid_columnconfigure(0, weight=1)

        self.progress_banner = GlobalProgressBanner(right_col)
        self.progress_banner.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.progress_bar = self.progress_banner.progress_bar

        tabs = ctk.CTkTabview(
            right_col,
            fg_color="#FFFFFF",
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
            segmented_button_fg_color=BG_SUBTLE,
            segmented_button_selected_color=ACCENT,
            segmented_button_selected_hover_color=ACCENT_HOVER,
            segmented_button_unselected_color="#5D626C",
            segmented_button_unselected_hover_color="#464A54",
            text_color="#FFFFFF",
        )
        tabs.grid(row=1, column=0, sticky="nsew")
        self.xml_tabs = tabs

        # --- вкладка 1: «Лог и статистика» -----------------------------------
        tab_log = tabs.add("Лог и статистика")
        tab_log.grid_rowconfigure(1, weight=1)
        for c in range(4):
            tab_log.grid_columnconfigure(c, weight=1, uniform="stat")

        cards_data = (
            ("cnt_par", "Исправлено\nабзацев"),
            ("cnt_head", "Найдено\nглав"),
            ("cnt_ocr", "Склеено\nOCR-строк"),
            ("cnt_links", "Удалено\nбитых ссылок"),
        )
        for col, (attr, caption) in enumerate(cards_data):
            card = AnimatedStatCard(tab_log, caption=caption)
            card.grid(row=0, column=col, sticky="nsew", padx=5, pady=(12, 12))
            self._stat_cards[attr] = card
            setattr(self, attr, card.value_lbl)

        self.log_box = self._textbox(tab_log, mono=True, wrap="word")
        self.log_box.configure(state="disabled")
        self.log_box.grid(row=1, column=0, columnspan=4, sticky="nsew", padx=14, pady=(0, 14))

        # --- вкладка 2: «Лайв-превью» ---------------------------------------
        tab_live = tabs.add("Лайв-превью")
        tab_live.grid_rowconfigure(0, weight=1)
        tab_live.grid_columnconfigure(0, weight=1)

        self.live_preview = LivePreviewPanel(
            tab_live,
            on_saved=self._on_live_preview_saved,
            on_open_folder=self._open_path_folder,
            on_log=self.append_log,
        )
        self.live_preview.grid(row=0, column=0, sticky="nsew")

        # --- вкладка 3: «Структура и XML» ------------------------------------
        tab_xml = tabs.add("Структура и XML")
        tab_xml.grid_rowconfigure(3, weight=1)
        tab_xml.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            tab_xml,
            text="ДЕРЕВО ГЛАВ ВЫБРАННОГО ФАЙЛА",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(12, 4))
        self.tree_box = self._textbox(tab_xml)
        self.tree_box.configure(state="disabled", height=120)
        self.tree_box.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))

        bottom = ctk.CTkFrame(tab_xml, fg_color="transparent")
        bottom.grid(row=2, column=0, sticky="ew", padx=14)
        bottom.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            bottom,
            text="ПРЕДПРОСМОТР ОЧИЩЕННОГО XML (150 СТРОК)",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, sticky="w")
        self.open_folder_btn = ctk.CTkButton(
            bottom,
            text="Открыть папку с файлом",
            width=185,
            fg_color="#FFFFFF",
            hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            border_width=1,
            border_color=BORDER,
            corner_radius=8,
            font=("Segoe UI", 12),
            height=30,
            command=self._open_preview_folder,
        )
        self.open_folder_btn.grid(row=0, column=1, padx=(8, 0))

        self.xml_box = self._textbox(tab_xml, mono=True)
        self.xml_box.configure(state="disabled")
        self.xml_box.grid(row=3, column=0, sticky="nsew", padx=14, pady=(6, 14))

    # -- предпросмотр структуры, XML и лайв-редактор -------------------------

    def open_item_live_preview(self, item: dict, switch_tab: bool = True) -> None:
        """Открывает любой файл очереди (до или после обработки) в лайв-превью."""
        self.preview_item = item
        self._highlight_selected_item(item)
        stats = item.get("stats")

        if stats and stats.get("result_xml"):
            orig_xml = stats.get("original_xml") or stats["result_xml"]
            self.live_preview.load_document(
                item["path"],
                stats["result_xml"],
                original_xml=orig_xml,
                stage="Готово",
                save_target=stats.get("fixed_path") or item["path"],
            )
        else:
            try:
                xml_text, enc = load_file_as_fb2_xml(Path(item["path"]))
                item["enc_lbl"].configure(text=f"кодировка: {enc}")
                target = stats.get("fixed_path") if stats else None
                if not target:
                    p = Path(item["path"])
                    stem = p.stem[:-4] if p.name.lower().endswith(".fb2.zip") else p.stem
                    target = str(p if p.suffix.lower() in FB2_EXTS else p.with_name(f"{stem}_fixed.fb2"))
                self.live_preview.load_document(
                    item["path"],
                    xml_text,
                    original_xml=xml_text,
                    stage="Исходник",
                    save_target=target,
                )
            except Exception as exc:
                self.append_log(f"[WARNING] Не удалось открыть «{item['path']}» в лайв-превью: {exc}")
                return

        if switch_tab:
            try:
                self.xml_tabs.set("Лайв-превью")
            except Exception:
                pass

    def _on_live_preview_saved(self, target_path: str, full_xml: str, root) -> None:
        item = self._selected_item or self.preview_item
        if not item:
            return
        stats = item.get("stats") or {
            "path": item["path"],
            "name": Path(item["path"]).name,
            "status": "done",
            "paragraphs_fixed": 0,
            "headings_found": 0,
            "ocr_merged": 0,
            "broken_links_removed": 0,
            "metadata_restored": 0,
        }
        stats["fixed_path"] = target_path
        stats["result_xml"] = full_xml
        stats["preview_lines"] = full_xml.splitlines()[:150]
        if root is not None:
            stats["tree"] = FB2RepairEngine.build_structure(root)
        item["stats"] = stats
        self._render_structure_tab(stats)

    def _render_structure_tab(self, stats: dict) -> None:
        tree_lines = []
        for node in stats.get("tree", []):
            indent = "    " * int(node.get("depth", 0))
            tree_lines.append(f"{indent}§ {node.get('title', '')}")
        if not tree_lines:
            tree_lines = ["(в книге нет секций <section>)"]
        preview = "\n".join(stats.get("preview_lines", [])) or "(пусто)"

        self.tree_box.configure(state="normal")
        self.tree_box.delete("1.0", "end")
        self.tree_box.insert("1.0", "\n".join(tree_lines))
        self.tree_box.configure(state="disabled")

        self.xml_box.configure(state="normal")
        self.xml_box.delete("1.0", "end")
        self.xml_box.insert("1.0", preview)
        self.xml_box.configure(state="disabled")

    def show_preview(self, item: dict):
        """Открывает «Структура и XML» и загружает файл в лайв-превью."""
        self.preview_item = item
        self._highlight_selected_item(item)
        stats = item.get("stats")
        if not stats:
            self.open_item_live_preview(item, switch_tab=True)
            self.append_log(f"«{Path(item['path']).name}» открыт в лайв-превью (до обработки)")
            return
        self.open_item_live_preview(item, switch_tab=False)
        try:
            self.xml_tabs.set("Структура и XML")
        except Exception:
            pass
        self._render_structure_tab(stats)

    def _open_path_folder(self, path: str | None) -> None:
        if not path:
            return
        folder = str(Path(path).parent)
        try:
            if os.name == "nt":
                os.startfile(folder)
            else:
                log.info(f"Папка с файлом: {folder}")
        except Exception as e:
            self.append_log(f"Не удалось открыть папку: {e}")

    def _open_preview_folder(self):
        item = getattr(self, "preview_item", None) or (self.queue[-1] if self.queue else None)
        path = None
        if item and item.get("stats"):
            path = item["stats"].get("fixed_path") or item["stats"].get("path")
        elif item:
            path = item["path"]
        self._open_path_folder(path)

    # -- обработчики очереди и импорта -------------------------------------

    def import_paths(self, paths, open_preview: bool = True, switch_tab: bool = False) -> list[dict]:
        """Добавляет список файлов (.fb2 и импортируемых) в очередь и открывает первый в превью."""
        added_items: list[dict] = []
        for raw_p in paths or []:
            p = Path(raw_p)
            if p.suffix.lower() not in ALL_EXTS:
                self.append_log(f"[WARNING] Формат «{p.suffix or p.name}» не поддерживается")
                continue
            item = self._add_item(str(p))
            if item is not None:
                added_items.append(item)

        skipped = len(paths or []) - len(added_items)
        if added_items:
            fb2_count = sum(1 for it in added_items if Path(it["path"]).suffix.lower() in FB2_EXTS)
            conv_count = len(added_items) - fb2_count
            parts = []
            if fb2_count:
                parts.append(f"FB2: {fb2_count}")
            if conv_count:
                parts.append(f"импорт с конвертацией: {conv_count}")
            msg = f"Добавлено книг ({', '.join(parts)})"
            if skipped > 0:
                msg += f", пропущено: {skipped}"
            self.append_log(msg)
            if open_preview:
                self.open_item_live_preview(added_items[0], switch_tab=switch_tab)
        elif paths:
            self.append_log("Выбранные файлы уже находятся в очереди или не поддерживаются")
        return added_items

    def add_files(self):
        paths = filedialog.askopenfilenames(
            title="Выберите файлы",
            filetypes=[
                ("Книги (FB2 + импорт)", " ".join(f"*{e}" for e in sorted(ALL_EXTS))),
                ("Все файлы", "*.*"),
            ],
        )
        if paths:
            self.import_paths(paths, open_preview=True, switch_tab=False)

    def import_book(self):
        """Импорт книги: принимает как FB2 / FB2.ZIP, так и TXT / HTML / EPUB / DOCX / RTF."""
        paths = filedialog.askopenfilenames(
            title="Импорт книги (FB2, FB2.ZIP, EPUB, DOCX, TXT, HTML, RTF)",
            filetypes=[
                ("Все поддерживаемые книги", " ".join(f"*{e}" for e in sorted(ALL_EXTS))),
                ("FictionBook 2.0 (*.fb2, *.zip)", "*.fb2 *.zip"),
                (
                    "Книги для конвертации",
                    " ".join(f"*{e}" for e in sorted(IMPORT_EXTS - {".zip"})),
                ),
                ("Все файлы", "*.*"),
            ],
        )
        if not paths:
            return
        self.import_paths(paths, open_preview=True, switch_tab=True)

    def add_folder(self):
        folder = filedialog.askdirectory(title="Выберите папку с книгами")
        if not folder:
            return
        try:
            found = sorted(
                p for p in Path(folder).rglob("*")
                if p.is_file() and p.suffix.lower() in ALL_EXTS
            )
        except OSError as e:
            self.append_log(f"Ошибка обхода папки: {e}")
            return
        added = sum(1 for p in found if self._add_item(str(p)))
        self.append_log(f"В папке найдено книг: {len(found)}, добавлено в очередь: {added}")
        if added and self.queue:
            self.open_item_live_preview(self.queue[0], switch_tab=False)

    def clear_queue(self):
        if self.running:
            self.append_log("Очередь нельзя очистить во время обработки")
            return
        for item in list(self.queue):
            try:
                item["card"].destroy()
            except Exception:
                pass
        self.queue.clear()
        self.preview_item = None
        self._selected_item = None
        self._update_queue_count()
        self.progress_banner.reset()
        self._update_counter_cards()

    def refresh_models(self):
        """Асинхронно запрашивает client.models.list() с поддержкой API-ключа."""
        url = normalize_base_url(self.url_entry.get())
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, url)
        api_key = self.api_key_entry.get().strip()
        self.save_settings()

        self.refresh_btn.configure(state="disabled", text="Поиск…")
        self.status_badge.set_status("Подключение к серверу…", "loading")
        if not self.running:
            self.progress_bar.set_indeterminate(True)

        engine = FB2RepairEngine(on_log=lambda msg: self._ui(self.append_log, msg))

        def worker():
            try:
                client = engine.make_client(url, api_key=api_key, timeout=15.0)
                models = engine.list_models(client)
                if not models:
                    raise ValueError("сервер вернул пустой список моделей")

                def ok():
                    current = self.model_menu.get()
                    target = current if current in models else models[0]
                    self.model_menu.configure(values=models)
                    self.model_menu.set(target)
                    self.status_badge.set_status(
                        f"Подключено ({len(models)}): {target}", "ok"
                    )
                    self.refresh_btn.configure(state="normal", text="Обновить")
                    if not self.running:
                        self.progress_bar.set_indeterminate(False)
                    self.save_settings()
                    self.append_log(f"[INFO] Подключено к {url}; доступно моделей: {len(models)}")

                self._ui(ok)
            except Exception as e:
                kind, msg = classify_api_error(e)
                if kind == "auth":
                    reason = msg_catalog.describe("ai_auth")["message"]
                    msg = f"{reason}\nПроверьте поле API-ключа рядом с адресом сервера и нажмите «Обновить»."

                def fail():
                    state = "error" if kind == "auth" else ("warn" if kind == "empty" else "idle")
                    self.status_badge.set_status(msg, state)
                    self.refresh_btn.configure(state="normal", text="Обновить")
                    if not self.running:
                        self.progress_bar.set_indeterminate(False)

                self._ui(fail)
                if kind == "auth":
                    engine.error(msg)
                else:
                    engine.warn(f"Не удалось получить список моделей: {e}")

        threading.Thread(target=worker, daemon=True).start()

    # -- запуск и остановка обработки ---------------------------------------

    def run_processing(self):
        if self.running:
            return
        if not self.queue:
            self.append_log("Очередь пуста — добавьте книги (.fb2, .fb2.zip и др.)")
            return
        pending = list(self.queue)
        total = len(pending)
        self.running = True
        self.stop_event.clear()
        self.run_btn.configure(state="disabled", text="Обработка · 0%…")
        self.stop_btn.configure(
            state="normal",
            border_color=ERR_RED,
            text_color=ERR_RED,
            hover_color=ERR_BG,
        )
        self.progress_bar.set_indeterminate(False)

        use_ai = bool(self.var_ai_on.get())
        base_url = normalize_base_url(self.url_entry.get())
        api_key = self.api_key_entry.get().strip()
        chosen = self.model_menu.get()
        model = "" if chosen.startswith("—") else chosen
        self.save_settings()

        if use_ai and not model:
            self.append_log("ИИ включён, но модель не выбрана — обработка пойдёт в режиме lxml")
        save_mode = self.var_save_mode.get()
        flags = {
            "fix_encoding": self.var_fix_encoding.get(),
            "fix_structure": self.var_fix_structure.get(),
            "ai_metadata": self.var_ai_metadata.get(),
            "ai_headings": self.var_ai_headings.get(),
            "ai_ocr": self.var_ai_ocr.get(),
        }

        enabled_stages = {"encoding", "save"}
        if flags["fix_structure"]:
            enabled_stages.add("structure")
        if use_ai and model:
            if flags["ai_metadata"]:
                enabled_stages.add("metadata")
            if flags["ai_headings"]:
                enabled_stages.add("headings")
            if flags["ai_ocr"]:
                enabled_stages.add("ocr")

        self.progress_banner.start_run(Path(pending[0]["path"]).name, enabled_stages)
        self.live_preview.clear_activity()

        def worker():
            totals = {
                "paragraphs_fixed": 0,
                "headings_found": 0,
                "ocr_merged": 0,
                "broken_links_removed": 0,
            }
            saw_auth_error = False

            for idx, item in enumerate(pending):
                if self.stop_event.is_set():
                    break

                def prep_item(it=item):
                    self._set_item_status(it, "В работе…")
                    self._highlight_selected_item(it)
                    self.progress_banner.set_file(Path(it["path"]).name, enabled_stages)
                    it["edits_lbl"].configure(text="подготовка файла…")
                    if (
                        not self.live_preview._file_path
                        or Path(self.live_preview._file_path) != Path(it["path"])
                    ):
                        self.open_item_live_preview(it, switch_tab=False)

                self._ui(prep_item)

                def on_stage_preview(stage, xml_text, st, highlight_text="", it=item):
                    def apply_stage():
                        if it is self._selected_item or it is self.preview_item or total == 1:
                            if (
                                not self.live_preview._file_path
                                or Path(self.live_preview._file_path) != Path(it["path"])
                            ):
                                self.live_preview.load_document(
                                    it["path"],
                                    xml_text,
                                    original_xml=st.get("original_xml") or xml_text,
                                    stage=stage,
                                    save_target=st.get("fixed_path") or it["path"],
                                )
                            else:
                                self.live_preview.update_live_stage(
                                    xml_text,
                                    stage,
                                    st,
                                    highlight_text=highlight_text,
                                )

                    self._ui(apply_stage)

                def on_engine_event(ev: dict, it=item):
                    def handle_ev():
                        etype = ev.get("type")
                        if etype == "stage":
                            sid = ev.get("stage_id", "")
                            st_val = ev.get("state", "pending")
                            detail = ev.get("detail", "")
                            self.progress_banner.set_stage(sid, st_val, detail)
                            if st_val == "active":
                                it["edits_lbl"].configure(text=f"этап: {sid}…")
                        elif etype == "batch":
                            lbl = ev.get("stage_label", "")
                            bi = int(ev.get("batch_idx", 0))
                            bt = int(ev.get("batch_total", 1))
                            det = ev.get("detail", "")
                            self.progress_banner.set_batch(lbl, bi, bt, det)
                            it["edits_lbl"].configure(text=f"ИИ: {lbl} · батч {bi}/{bt}")
                            self.live_preview.push_activity("batch", f"{lbl} · батч {bi}/{bt}: {det}")
                            self.live_preview.set_activity_hint(f"{lbl}: батч {bi}/{bt}")
                        elif etype == "stream":
                            tps = float(ev.get("tok_per_sec", 0.0))
                            toks = int(ev.get("tokens", 0))
                            thk = bool(ev.get("thinking", False))
                            self.progress_banner.set_stream_speed(tps, toks, thk)
                            self.live_preview.set_activity_hint(
                                f"⚡ {tps:.1f} ток/с · {toks} ток. · {ev.get('stage', '')}"
                            )
                        elif etype == "edit":
                            self.live_preview.push_activity(
                                ev.get("kind", "edit"),
                                ev.get("summary", ""),
                                ev.get("search_text", ""),
                            )
                        elif etype == "stats":
                            st_d = ev.get("stats") or {}
                            live_totals = {
                                k: totals[k] + int(st_d.get(k, 0) or 0)
                                for k in totals
                            }
                            self._update_counter_cards(live_totals)
                            self.progress_banner.update_mini_stats(live_totals)
                            self._set_item_edits(it, st_d)

                    self._ui(handle_ev)

                engine = FB2RepairEngine(
                    on_log=lambda msg: self._ui(self.append_log, msg),
                    on_progress=(lambda frac, i=idx: self._ui(self.set_progress, (i + frac) / total)),
                    stop_event=self.stop_event,
                    on_preview=on_stage_preview,
                    on_event=on_engine_event,
                )
                try:
                    stats = engine.process_file(
                        item["path"],
                        use_ai=use_ai,
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        save_mode=save_mode,
                        **flags,
                    )
                except Exception as e:
                    stats = {
                        "status": "error",
                        "paragraphs_fixed": 0,
                        "headings_found": 0,
                        "ocr_merged": 0,
                        "broken_links_removed": 0,
                        "fixed_path": None,
                    }
                    self._ui(self.append_log, f"[ERROR] Не удалось обработать {item['path']}: {e}")

                if engine.auth_error:
                    saw_auth_error = True
                item["stats"] = stats

                enc = stats.get("encoding_in")
                if enc:
                    self._ui(lambda it=item, e=enc: it["enc_lbl"].configure(text=f"кодировка: {e}"))
                st = stats.get("status")
                if st == "done":
                    label = "Готово"
                    self.preview_item = item
                    if stats.get("result_xml"):
                        self._ui(
                            lambda it=item, s=stats: self.live_preview.load_document(
                                it["path"],
                                s["result_xml"],
                                original_xml=s.get("original_xml") or s["result_xml"],
                                stage="Готово",
                                save_target=s.get("fixed_path") or it["path"],
                            )
                        )
                elif st == "error":
                    label = "Ошибка"
                else:
                    label = "Остановлено"
                self._ui(self._set_item_status, item, label)
                if stats.get("fixed_path"):
                    self._ui(self._set_item_edits, item, stats)
                for k in totals:
                    totals[k] += int(stats.get(k, 0) or 0)
                snapshot = dict(totals)
                self._ui(self._update_counter_cards, snapshot)
                self._ui(self.progress_banner.update_mini_stats, snapshot)

            def finish():
                self.running = False
                stopped = self.stop_event.is_set()
                self.run_btn.configure(state="normal", text="Запустить обработку")
                self.stop_btn.configure(
                    state="disabled",
                    border_color=BORDER,
                    text_color=TXT_MAIN,
                    hover_color=NEUTRAL_HOVER,
                )
                self.progress_banner.finish_run(stopped=stopped)
                if saw_auth_error:
                    self.status_badge.set_status(
                        "Ошибка авторизации (401/403): проверьте API-ключ", "error"
                    )
                if not stopped:
                    self.set_progress(1.0)
                    self.live_preview.set_activity_hint("Обработка завершена ✓")
                else:
                    self.live_preview.set_activity_hint("Остановлено пользователем")
                self.append_log(
                    "Очередь остановлена пользователем."
                    if stopped
                    else "Обработка очереди завершена."
                )

            self._ui(finish)

        threading.Thread(target=worker, daemon=True).start()

    def stop_processing(self):
        if self.running:
            self.stop_event.set()
            self.append_log("Запрошена остановка — завершаю текущий шаг...")

    # -- карточки-счётчики --------------------------------------------------

    def _update_counter_cards(self, totals: dict | None = None):
        if totals is None:
            totals = {
                "paragraphs_fixed": 0,
                "headings_found": 0,
                "ocr_merged": 0,
                "broken_links_removed": 0,
            }
            for item in self.queue:
                s = item.get("stats") or {}
                for k in totals:
                    totals[k] += int(s.get(k, 0) or 0)
        mapping = (
            ("cnt_par", totals["paragraphs_fixed"]),
            ("cnt_head", totals["headings_found"]),
            ("cnt_ocr", totals["ocr_merged"]),
            ("cnt_links", totals["broken_links_removed"]),
        )
        for attr, val in mapping:
            card = self._stat_cards.get(attr)
            if card is not None:
                card.set_value(int(val), animate=not self._closing)


def _run_self_test(report_path: str | None = None) -> int:
    """Самопроверка собранного приложения (GUI, движок, лайв-превью, API-клиент)."""
    checks: list[str] = []
    app = None
    result = {
        "ok": False,
        "frozen": bool(getattr(sys, "frozen", False)),
        "app_dir": str(get_app_dir()),
        "checks": checks,
        "error": None,
    }
    try:
        ctk.set_appearance_mode("light")
        app = FB2RepairApp(config_path=None)
        app.update()
        assert str(app.cget("fg_color")).upper().lstrip("#") == BG_MAIN.lstrip("#").upper()
        assert hasattr(app, "live_preview") and hasattr(app, "progress_bar") and hasattr(app, "status_badge")
        checks.append("gui_init_ok")

        sample_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">\n'
            '  <description><title-info><book-title>Тест EXE</book-title></title-info></description>\n'
            '  <body>\n'
            '    <section><title><p>Глава 1</p></title>\n'
            '      <p><p>Вложенный текст</p> и <a l:href="#missing">ссылка</a>.</p>\n'
            '    </section>\n'
            '    <binary id="c.png" content-type="image/png">QUJD</binary>\n'
            '  </body>\n'
            '</FictionBook>\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "probe.fb2"
            src.write_text(sample_xml, encoding="utf-8")

            eng = FB2RepairEngine()
            stats = eng.process_file(src, use_ai=False, save_mode="sidecar")
            assert stats["status"] == "done", f"unexpected status: {stats}"
            assert stats["broken_links_removed"] == 1
            out_txt = Path(stats["fixed_path"]).read_text(encoding="utf-8")
            assert "#missing" not in out_txt and "QUJD" in out_txt
            checks.append("engine_repair_ok")

            app.live_preview.load_document(
                str(src),
                out_txt,
                original_xml=out_txt,
                stage="Готово",
                save_target=str(tmp_dir / "live_saved.fb2"),
            )
            app.live_preview.meta_title_entry.delete(0, "end")
            app.live_preview.meta_title_entry.insert(0, "Обновлённый заголовок")
            app.live_preview.meta_apply_btn.invoke()
            app.update()
            saved_ok, saved_path = app.live_preview.save_changes()
            assert saved_ok, f"live save failed: {saved_path}"
            saved_txt = Path(saved_path).read_text(encoding="utf-8")
            assert "Обновлённый заголовок" in saved_txt and "QUJD" in saved_txt
            checks.append("live_preview_save_ok")

        assert normalize_base_url("127.0.0.1:1337") == "http://127.0.0.1:1337/v1"
        client = FB2RepairEngine().make_client("http://127.0.0.1:1337/v1", api_key="test-key")
        assert client is not None
        checks.append("api_client_ok")

        app.clipboard_clear()
        app.clipboard_append("  atomic-exe-key\n")
        app.update()
        assert app.paste_api_key() is True
        assert app.api_key_entry.get() == "atomic-exe-key"
        assert app.api_key_entry.cget("show") == "•"
        checks.append("clipboard_paste_ok")

        result["ok"] = True
        return 0
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return 1
    finally:
        if app is not None:
            try:
                app._on_close()
            except Exception:
                pass
        if report_path:
            try:
                Path(report_path).write_text(
                    json.dumps(result, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass


def main():
    args = sys.argv[1:]
    if args and args[0] == "--self-test":
        report = args[1] if len(args) > 1 else None
        sys.exit(_run_self_test(report))
    ctk.set_appearance_mode("light")
    app = FB2RepairApp()
    app.mainloop()


if __name__ == "__main__":
    main()
