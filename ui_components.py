# -*- coding: utf-8 -*-
"""UI-компоненты, палитра и хранилище настроек для FB2 Repair Studio."""

from __future__ import annotations

import json
import math
import time
import tkinter as tk
from pathlib import Path

import customtkinter as ctk

# ---------------------------------------------------------------------------
# Обновлённая редакционная монохромная палитра
# ---------------------------------------------------------------------------

BG_MAIN = "#F6F7F9"        # мягкий светлый фон окна
BG_CARD = "#FFFFFF"        # белые карточки поверх фона
BG_SUBTLE = "#F0F1F4"      # вторичный нейтральный фон
BORDER = "#E2E4E9"         # деликатная рамка
BORDER_ACTIVE = "#111215"  # активное выделение карточки

TXT_MAIN = "#111215"       # глубокий графитовый текст
TXT_SECOND = "#646973"     # приглушённый серый текст

ACCENT = "#111215"         # основной акцент (чёрные кнопки)
ACCENT_HOVER = "#2A2C33"
NEUTRAL = "#ECEEF2"        # нейтральные кнопки
NEUTRAL_TEXT = "#111215"
NEUTRAL_HOVER = "#E0E3E9"
INK_CHIP = "#18181B"       # тёмная плашка активного статуса

# Семантические акценты для статус-бейджей и диффа
OK_GREEN = "#1F7A4C"
OK_BG = "#EBF7F0"
ERR_RED = "#B83227"
ERR_BG = "#FDEEEC"
WARN_AMBER = "#B45309"
WARN_BG = "#FEF6E7"
INFO_BLUE = "#1D4ED8"
INFO_BG = "#EFF6FF"

DEFAULT_BASE_URL = "http://127.0.0.1:1337/v1"

SERVER_PRESETS = (
    ("Atomic :1337", "http://127.0.0.1:1337/v1"),
    ("LM Studio :1234", "http://127.0.0.1:1234/v1"),
    ("Ollama :11434", "http://127.0.0.1:11434/v1"),
)

DEFAULT_SETTINGS = {
    "base_url": DEFAULT_BASE_URL,
    "api_key": "",
    "model": "",
    "use_ai": True,
}


# ---------------------------------------------------------------------------
# Хранилище настроек подключения
# ---------------------------------------------------------------------------

class SettingsStore:
    """Чтение и сохранение настроек подключения к ИИ-серверу в JSON.

    При path=None работает только в памяти (удобно для изолированных тестов).
    """

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else None
        self._data = dict(DEFAULT_SETTINGS)

    def load(self) -> dict:
        result = dict(DEFAULT_SETTINGS)
        if self.path is not None and self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key in DEFAULT_SETTINGS:
                        if key in raw:
                            result[key] = raw[key]
            except Exception:
                pass
        self._data = dict(result)
        return dict(result)

    def save(self, data: dict) -> None:
        merged = dict(self._data)
        for key in DEFAULT_SETTINGS:
            if key in data:
                merged[key] = data[key]
        self._data = merged
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(merged, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Анимированный прогресс-бар без артефакта точки при 0.0
# ---------------------------------------------------------------------------

class AnimatedProgressBar(ctk.CTkFrame):
    """Плавный пилюлеобразный прогресс-бар на tk.Canvas.

    При значении 0.0 рисует только пустую дорожку без чёрной точки.
    Поддерживает плавный ease-out и indeterminate-режим ожидания.
    """

    def __init__(
        self,
        master,
        height: int = 8,
        track_color: str = "#E6E8EE",
        fill_color: str = ACCENT,
        bg_color: str = BG_CARD,
        **kw,
    ):
        super().__init__(master, fg_color=bg_color, height=height, corner_radius=0, **kw)
        self._bar_h = max(6, int(height))
        self._track_color = track_color
        self._fill_color = fill_color
        self._bg_color = bg_color
        self._current = 0.0
        self._target = 0.0
        self._indeterminate = False
        self._shimmer_phase = 0.0
        self._anim_id: str | None = None
        self._stopped = False

        self.canvas = tk.Canvas(
            self,
            height=self._bar_h,
            bg=self._bg_color,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill="x", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._redraw())

    def get(self) -> float:
        return self._target

    def set(self, target: float, animate: bool = True) -> None:
        val = max(0.0, min(1.0, float(target)))
        self._target = val
        if self._indeterminate:
            self._indeterminate = False
        if not animate or abs(val - self._current) < 0.004:
            self._cancel_anim()
            self._current = val
            self._redraw()
            return
        self._ensure_anim()

    def set_indeterminate(self, active: bool) -> None:
        active = bool(active)
        if active == self._indeterminate:
            return
        self._indeterminate = active
        if active:
            self._shimmer_phase = 0.0
            self._ensure_anim()
        else:
            self._cancel_anim()
            self._redraw()

    def stop(self) -> None:
        self._stopped = True
        self._indeterminate = False
        self._cancel_anim()

    def _cancel_anim(self) -> None:
        if self._anim_id is not None:
            try:
                self.after_cancel(self._anim_id)
            except Exception:
                pass
            self._anim_id = None

    def _ensure_anim(self) -> None:
        if self._stopped or self._anim_id is not None:
            return
        try:
            if not self.winfo_exists():
                return
            self._anim_id = self.after(16, self._tick)
        except Exception:
            self._anim_id = None

    def _tick(self) -> None:
        self._anim_id = None
        if self._stopped:
            return
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return

        if self._indeterminate:
            self._shimmer_phase = (self._shimmer_phase + 0.032) % (2.0 * math.pi)
            self._redraw()
            self._ensure_anim()
            return

        diff = self._target - self._current
        if abs(diff) <= 0.005:
            self._current = self._target
            self._redraw()
            return
        self._current += diff * 0.25
        self._redraw()
        self._ensure_anim()

    def _draw_pill(self, x0: float, x1: float, color: str) -> None:
        h = self._bar_h
        if x1 - x0 <= 0.5:
            return
        if x1 - x0 < h:
            x1 = x0 + h
        r = h / 2.0
        self.canvas.create_oval(x0, 0, x0 + h, h, fill=color, outline="")
        self.canvas.create_oval(x1 - h, 0, x1, h, fill=color, outline="")
        if x1 - x0 > h:
            self.canvas.create_rectangle(x0 + r, 0, x1 - r, h, fill=color, outline="")

    def _redraw(self) -> None:
        try:
            if not self.canvas.winfo_exists():
                return
        except Exception:
            return
        w = max(self.canvas.winfo_width(), 1)
        self.canvas.delete("all")
        self._draw_pill(0, w, self._track_color)

        if self._indeterminate:
            seg_w = max(self._bar_h * 2.5, w * 0.26)
            norm = 0.5 * (1.0 - math.cos(self._shimmer_phase))
            x0 = norm * max(0.0, w - seg_w)
            self._draw_pill(x0, x0 + seg_w, self._fill_color)
            return

        if self._current <= 0.001:
            return  # строго пустая дорожка без артефактной точки
        fill_w = max(float(self._bar_h), w * self._current)
        self._draw_pill(0.0, min(float(w), fill_w), self._fill_color)


# ---------------------------------------------------------------------------
# Анимированная карточка статистики
# ---------------------------------------------------------------------------

class AnimatedStatCard(ctk.CTkFrame):
    """Карточка счётчика с плавным перекатом чисел и двухстрочной подписью."""

    def __init__(self, master, caption: str, **kw):
        super().__init__(
            master,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
            **kw,
        )
        self._current = 0.0
        self._displayed = 0
        self._target = 0
        self._roll_id: str | None = None
        self._flash_id: str | None = None
        self._stopped = False

        self.value_lbl = ctk.CTkLabel(
            self,
            text="0",
            text_color=TXT_MAIN,
            font=("Segoe UI", 24, "bold"),
            anchor="center",
        )
        self.value_lbl.pack(fill="x", padx=10, pady=(12, 2))

        self.caption_lbl = ctk.CTkLabel(
            self,
            text=caption,
            text_color=TXT_SECOND,
            font=("Segoe UI", 11),
            anchor="center",
            justify="center",
            wraplength=135,
        )
        self.caption_lbl.pack(fill="x", padx=8, pady=(0, 12))

    def set_value(self, target: int, animate: bool = True) -> None:
        val = max(0, int(target))
        if val == self._target and val == self._displayed:
            return
        changed = val != self._target
        self._target = val
        self._cancel_roll()

        if not animate or abs(val - self._displayed) <= 1:
            self._current = float(val)
            self._displayed = val
            self.value_lbl.configure(text=str(val))
        else:
            self._schedule_roll()

        if changed and animate and val > 0:
            self._flash_border()

    def _flash_border(self) -> None:
        if self._stopped:
            return
        self._cancel_flash()
        try:
            if not self.winfo_exists():
                return
            self.configure(border_color=BORDER_ACTIVE)
            self._flash_id = self.after(240, self._restore_border)
        except Exception:
            pass

    def _restore_border(self) -> None:
        self._flash_id = None
        if self._stopped:
            return
        try:
            if self.winfo_exists():
                self.configure(border_color=BORDER)
        except Exception:
            pass

    def _cancel_roll(self) -> None:
        if self._roll_id is not None:
            try:
                self.after_cancel(self._roll_id)
            except Exception:
                pass
            self._roll_id = None

    def _cancel_flash(self) -> None:
        if self._flash_id is not None:
            try:
                self.after_cancel(self._flash_id)
            except Exception:
                pass
            self._flash_id = None

    def _schedule_roll(self) -> None:
        if self._stopped:
            return
        try:
            if self.winfo_exists():
                self._roll_id = self.after(18, self._step_roll)
        except Exception:
            self._roll_id = None

    def _step_roll(self) -> None:
        self._roll_id = None
        if self._stopped:
            return
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        diff = self._target - self._current
        if abs(diff) <= 0.6:
            self._current = float(self._target)
            self._displayed = self._target
            self.value_lbl.configure(text=str(self._target))
            return
        self._current += diff * 0.35
        shown = int(round(self._current))
        if shown != self._displayed:
            self._displayed = shown
            self.value_lbl.configure(text=str(shown))
        self._schedule_roll()

    def stop(self) -> None:
        self._stopped = True
        self._cancel_roll()
        self._cancel_flash()


# ---------------------------------------------------------------------------
# Статус-бейдж с пульсирующей точкой
# ---------------------------------------------------------------------------

_BADGE_STYLES = {
    "idle": (BG_SUBTLE, BORDER, TXT_SECOND, TXT_SECOND),
    "loading": (INFO_BG, "#BFDBFE", INFO_BLUE, INFO_BLUE),
    "ok": (OK_BG, "#BCE3CD", OK_GREEN, OK_GREEN),
    "warn": (WARN_BG, "#FDE68A", WARN_AMBER, WARN_AMBER),
    "error": (ERR_BG, "#FECACA", ERR_RED, ERR_RED),
}

_PULSE_DOTS = ("#1D4ED8", "#60A5FA", "#93C5FD", "#60A5FA")


class StatusBadge(ctk.CTkFrame):
    """Компактный статус-бейдж с индикаторной точкой и пульсацией при загрузке."""

    def __init__(self, master, text: str = "", state: str = "idle", **kw):
        fg, bd, dot_c, txt_c = _BADGE_STYLES.get(state, _BADGE_STYLES["idle"])
        super().__init__(
            master,
            fg_color=fg,
            border_width=1,
            border_color=bd,
            corner_radius=999,
            height=28,
            **kw,
        )
        self._state = state
        self._pulse_idx = 0
        self._pulse_id: str | None = None
        self._stopped = False

        self.dot_lbl = ctk.CTkLabel(
            self,
            text="●",
            text_color=dot_c,
            font=("Segoe UI", 10, "bold"),
            width=14,
        )
        self.dot_lbl.pack(side="left", padx=(10, 4), pady=2)

        self.text_lbl = ctk.CTkLabel(
            self,
            text=text,
            text_color=txt_c,
            font=("Segoe UI", 11),
            anchor="w",
        )
        self.text_lbl.pack(side="left", padx=(0, 12), pady=2)

    def set_status(self, text: str, state: str = "idle") -> None:
        self._state = state
        fg, bd, dot_c, txt_c = _BADGE_STYLES.get(state, _BADGE_STYLES["idle"])
        try:
            if not self.winfo_exists():
                return
            self.configure(fg_color=fg, border_color=bd)
            self.dot_lbl.configure(text_color=dot_c)
            self.text_lbl.configure(text=text, text_color=txt_c)
        except Exception:
            return

        if state == "loading":
            self._start_pulse()
        else:
            self._stop_pulse()

    def cget(self, attribute_name: str):
        if attribute_name == "text":
            return self.text_lbl.cget("text")
        return super().cget(attribute_name)

    def _start_pulse(self) -> None:
        if self._stopped or self._pulse_id is not None:
            return
        self._schedule_pulse()

    def _stop_pulse(self) -> None:
        if self._pulse_id is not None:
            try:
                self.after_cancel(self._pulse_id)
            except Exception:
                pass
            self._pulse_id = None

    def _schedule_pulse(self) -> None:
        if self._stopped:
            return
        try:
            if self.winfo_exists():
                self._pulse_id = self.after(150, self._tick_pulse)
        except Exception:
            self._pulse_id = None

    def _tick_pulse(self) -> None:
        self._pulse_id = None
        if self._stopped or self._state != "loading":
            return
        try:
            if not self.winfo_exists():
                return
            self._pulse_idx = (self._pulse_idx + 1) % len(_PULSE_DOTS)
            self.dot_lbl.configure(text_color=_PULSE_DOTS[self._pulse_idx])
            self._schedule_pulse()
        except Exception:
            pass

    def stop(self) -> None:
        self._stopped = True
        self._stop_pulse()


# ---------------------------------------------------------------------------
# Буфер обмена (поддержка Ctrl+V в любой раскладке и контекстное меню)
# ---------------------------------------------------------------------------

def _resolve_text_widget(widget) -> tk.Entry | tk.Text | None:
    """Возвращает базовый tk.Entry или tk.Text из любого виджета или обёртки CTk."""
    if widget is None:
        return None
    if isinstance(widget, ctk.CTkEntry):
        return widget._entry
    if isinstance(widget, ctk.CTkTextbox):
        return widget._textbox
    if isinstance(widget, (tk.Entry, tk.Text)):
        return widget
    return None


def _find_ctk_entry(widget) -> ctk.CTkEntry | None:
    cur = widget
    for _ in range(2):
        if isinstance(cur, ctk.CTkEntry):
            return cur
        cur = getattr(cur, "master", None)
        if cur is None:
            break
    return None


def _has_selection(target: tk.Entry | tk.Text) -> bool:
    ctk_entry = _find_ctk_entry(target)
    if ctk_entry is not None and getattr(ctk_entry, "_placeholder_text_active", False):
        return False
    try:
        if isinstance(target, tk.Entry):
            return bool(target.selection_present())
        return bool(target.tag_ranges("sel"))
    except tk.TclError:
        return False


def paste_into_widget(widget, strip_newlines: bool | None = None) -> bool:
    """Вставляет текст из буфера обмена в Entry/Text (корректно снимает placeholder)."""
    target = _resolve_text_widget(widget)
    if target is None:
        return False
    try:
        if str(target.cget("state")) != "normal":
            return False
        clip = target.clipboard_get()
    except tk.TclError:
        return False
    if not isinstance(clip, str) or clip == "":
        return False

    ctk_entry = _find_ctk_entry(target)
    if ctk_entry is not None and hasattr(ctk_entry, "_deactivate_placeholder"):
        ctk_entry._deactivate_placeholder()

    if isinstance(target, tk.Entry):
        do_strip = True if strip_newlines is None else bool(strip_newlines)
        text = clip.replace("\r", "").replace("\n", "") if do_strip else clip
        try:
            if target.selection_present():
                target.delete("sel.first", "sel.last")
        except tk.TclError:
            pass
        target.insert("insert", text)
        return True

    text = clip.replace("\r", "").replace("\n", "") if strip_newlines else clip
    try:
        if target.tag_ranges("sel"):
            target.delete("sel.first", "sel.last")
    except tk.TclError:
        pass
    target.insert("insert", text)
    try:
        target.event_generate("<KeyRelease>")
    except tk.TclError:
        pass
    return True


def copy_from_widget(widget) -> bool:
    """Копирует выделенный текст из Entry/Text в буфер обмена."""
    target = _resolve_text_widget(widget)
    if target is None or not _has_selection(target):
        return False
    try:
        if isinstance(target, tk.Entry):
            if str(target.cget("show") or "") != "":
                return False  # не копируем замаскированный ключ
            start, end = int(target.index("sel.first")), int(target.index("sel.last"))
            selected = target.get()[start:end]
        else:
            selected = target.get("sel.first", "sel.last")
        target.clipboard_clear()
        target.clipboard_append(selected)
        return True
    except tk.TclError:
        return False


def cut_from_widget(widget) -> bool:
    """Вырезает выделенный текст из редактируемого Entry/Text в буфер обмена."""
    target = _resolve_text_widget(widget)
    if target is None or str(target.cget("state")) != "normal" or not _has_selection(target):
        return False
    if isinstance(target, tk.Entry) and str(target.cget("show") or "") != "":
        target.delete("sel.first", "sel.last")
        return True
    if not copy_from_widget(target):
        return False
    try:
        target.delete("sel.first", "sel.last")
        if isinstance(target, tk.Text):
            target.event_generate("<KeyRelease>")
        return True
    except tk.TclError:
        return False


def select_all_in_widget(widget) -> bool:
    """Выделяет весь текст в Entry/Text (пропуская неактивный placeholder)."""
    target = _resolve_text_widget(widget)
    if target is None:
        return False
    ctk_entry = _find_ctk_entry(target)
    if ctk_entry is not None and getattr(ctk_entry, "_placeholder_text_active", False):
        return True
    try:
        if isinstance(target, tk.Entry):
            target.select_range(0, "end")
            target.icursor("end")
        else:
            target.tag_add("sel", "1.0", "end-1c")
            target.mark_set("insert", "end-1c")
        return True
    except tk.TclError:
        return False


def install_clipboard_support(root: tk.Misc) -> None:
    """Включает Ctrl+V/C/X/A в любой раскладке клавиатуры и русское меню ПКМ."""
    if getattr(root, "_clipboard_installed", False):
        return
    root._clipboard_installed = True

    ctx_menu = tk.Menu(root, tearoff=0)

    def on_ctrl_key(event):
        state = getattr(event, "state", 0)
        if state & 0x20000:  # Alt/AltGr не перехватываем
            return None
        target = _resolve_text_widget(getattr(event, "widget", None))
        if target is None:
            return None
        kc = getattr(event, "keycode", 0)
        ks = (getattr(event, "keysym", "") or "").lower()
        # На латинице (v/a/c/x) срабатывают нативные биндинги Tk <<Paste>>/<<Copy>>/<<Cut>>/<<SelectAll>>;
        # при русской или иной нелатинской раскладке обрабатываем по физическому keycode.
        if kc == 86 and ks != "v":
            paste_into_widget(target)
            return "break"
        if kc == 65 and ks != "a":
            select_all_in_widget(target)
            return "break"
        if kc == 67 and ks != "c":
            copy_from_widget(target)
            return "break"
        if kc == 88 and ks != "x":
            cut_from_widget(target)
            return "break"
        return None

    def show_context_menu(event):
        target = _resolve_text_widget(getattr(event, "widget", None))
        if target is None:
            return None
        try:
            target.focus_set()
        except tk.TclError:
            pass
        editable = str(target.cget("state")) == "normal"
        has_sel = _has_selection(target)
        try:
            has_clip = bool(target.clipboard_get())
        except tk.TclError:
            has_clip = False

        ctx_menu.delete(0, "end")
        ctx_menu.add_command(
            label="Вставить",
            state="normal" if (editable and has_clip) else "disabled",
            command=lambda t=target: paste_into_widget(t),
        )
        ctx_menu.add_command(
            label="Копировать",
            state="normal" if has_sel else "disabled",
            command=lambda t=target: copy_from_widget(t),
        )
        ctx_menu.add_command(
            label="Вырезать",
            state="normal" if (editable and has_sel) else "disabled",
            command=lambda t=target: cut_from_widget(t),
        )
        ctx_menu.add_separator()
        ctx_menu.add_command(
            label="Выделить всё",
            state="normal",
            command=lambda t=target: select_all_in_widget(t),
        )
        try:
            ctx_menu.tk_popup(event.x_root, event.y_root)
        finally:
            ctx_menu.grab_release()
        return "break"

    root._clipboard_ctrl_handler = on_ctrl_key
    root.bind_all("<Control-KeyPress>", on_ctrl_key, add="+")
    root.bind_all("<Button-3>", show_context_menu, add="+")


# ---------------------------------------------------------------------------
# Глобальная строка прогресса, степпер этапов и индикатор скорости ИИ
# ---------------------------------------------------------------------------

PIPELINE_STAGES = (
    ("encoding", "Кодировка"),
    ("structure", "Структура"),
    ("metadata", "Метаданные"),
    ("headings", "Главы"),
    ("ocr", "OCR"),
    ("save", "Сохранение"),
)


class PipelineStepper(ctk.CTkFrame):
    """Горизонтальный степпер этапов обработки книги с пульсацией активного шага."""

    def __init__(self, master, **kw):
        super().__init__(master, fg_color="transparent", **kw)
        self._names = dict(PIPELINE_STAGES)
        self._pills: dict[str, ctk.CTkLabel] = {}
        self._states: dict[str, str] = {}
        self._pulse_id: str | None = None
        self._pulse_on = False
        self._stopped = False

        for idx, (sid, label) in enumerate(PIPELINE_STAGES):
            pill = ctk.CTkLabel(
                self,
                text=f"○ {label}",
                fg_color=BG_SUBTLE,
                text_color=TXT_SECOND,
                corner_radius=999,
                font=("Segoe UI", 10),
                padx=8,
                height=22,
            )
            pill.pack(side="left", padx=(0 if idx == 0 else 4, 0))
            self._pills[sid] = pill
            self._states[sid] = "pending"

    def reset(self, enabled_stages: set[str] | None = None) -> None:
        self._stop_pulse()
        for sid in self._names:
            st = "pending" if (enabled_stages is None or sid in enabled_stages) else "skipped"
            self.set_stage(sid, st)

    def set_stage(self, stage_id: str, state: str) -> None:
        pill = self._pills.get(stage_id)
        if pill is None:
            return
        self._states[stage_id] = state
        name = self._names[stage_id]
        try:
            if not pill.winfo_exists():
                return
            if state == "active":
                pill.configure(text=f"● {name}", fg_color=ACCENT, text_color="#FFFFFF")
            elif state == "done":
                pill.configure(text=f"✓ {name}", fg_color=OK_BG, text_color=OK_GREEN)
            elif state == "skipped":
                pill.configure(text=f"– {name}", fg_color="#F5F6F8", text_color="#9CA3AF")
            else:
                pill.configure(text=f"○ {name}", fg_color=BG_SUBTLE, text_color=TXT_SECOND)
        except Exception:
            return

        if any(v == "active" for v in self._states.values()):
            self._start_pulse()
        else:
            self._stop_pulse()

    def _start_pulse(self) -> None:
        if self._stopped or self._pulse_id is not None:
            return
        self._schedule_pulse()

    def _stop_pulse(self) -> None:
        if self._pulse_id is not None:
            try:
                self.after_cancel(self._pulse_id)
            except Exception:
                pass
            self._pulse_id = None

    def _schedule_pulse(self) -> None:
        if self._stopped:
            return
        try:
            if self.winfo_exists():
                self._pulse_id = self.after(320, self._tick_pulse)
        except Exception:
            self._pulse_id = None

    def _tick_pulse(self) -> None:
        self._pulse_id = None
        if self._stopped:
            return
        active_ids = [sid for sid, st in self._states.items() if st == "active"]
        if not active_ids:
            return
        self._pulse_on = not self._pulse_on
        fg = "#2D313B" if self._pulse_on else ACCENT
        for sid in active_ids:
            try:
                if self._pills[sid].winfo_exists():
                    self._pills[sid].configure(fg_color=fg)
            except Exception:
                pass
        self._schedule_pulse()

    def stop(self) -> None:
        self._stopped = True
        self._stop_pulse()


class GlobalProgressBanner(ctk.CTkFrame):
    """Глобальная панель телеметрии поверх всех вкладок: прогресс, этапы, таймер и скорость ИИ."""

    def __init__(self, master, **kw):
        super().__init__(
            master,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
            **kw,
        )
        self._stopped = False
        self._running = False
        self._started_at = 0.0
        self._timer_id: str | None = None
        self._pulse_id: str | None = None
        self._pulse_idx = 0
        self._current_file = ""
        self._current_stage_label = ""

        self.grid_columnconfigure(0, weight=1)

        # Строка 0: статус файла + скорость стриминга + таймер + процент
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        top.grid_columnconfigure(1, weight=1)

        self.dot_lbl = ctk.CTkLabel(
            top, text="●", text_color=TXT_SECOND, font=("Segoe UI", 11, "bold"), width=14
        )
        self.dot_lbl.grid(row=0, column=0, padx=(0, 6))

        self.title_lbl = ctk.CTkLabel(
            top,
            text="Ожидание запуска",
            text_color=TXT_MAIN,
            font=("Segoe UI", 12, "bold"),
            anchor="w",
        )
        self.title_lbl.grid(row=0, column=1, sticky="ew", padx=(0, 8))

        right_meta = ctk.CTkFrame(top, fg_color="transparent")
        right_meta.grid(row=0, column=2, sticky="e")

        self.speed_pill = ctk.CTkLabel(
            right_meta,
            text="",
            fg_color=BG_SUBTLE,
            text_color=TXT_SECOND,
            corner_radius=999,
            font=("Segoe UI", 10, "bold"),
            padx=8,
            height=22,
        )
        self.speed_pill.pack(side="left", padx=(0, 8))

        self.timer_lbl = ctk.CTkLabel(
            right_meta,
            text="00:00",
            text_color=TXT_SECOND,
            font=("Consolas", 11),
            width=46,
        )
        self.timer_lbl.pack(side="left", padx=(0, 6))

        self.pct_lbl = ctk.CTkLabel(
            right_meta,
            text="0%",
            text_color=TXT_MAIN,
            font=("Segoe UI", 12, "bold"),
            width=40,
            anchor="e",
        )
        self.pct_lbl.pack(side="left")

        # Строка 1: плавный прогресс-бар
        self.progress_bar = AnimatedProgressBar(self, height=8, bg_color=BG_CARD)
        self.progress_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(2, 6))

        # Строка 2: степпер этапов + компактные счётчики
        bot = ctk.CTkFrame(self, fg_color="transparent")
        bot.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))
        bot.grid_columnconfigure(0, weight=1)

        self.stepper = PipelineStepper(bot)
        self.stepper.grid(row=0, column=0, sticky="w")

        self.mini_stats_lbl = ctk.CTkLabel(
            bot,
            text="Абзацы 0 · Главы 0 · OCR 0 · Ссылки 0",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10),
            anchor="e",
        )
        self.mini_stats_lbl.grid(row=0, column=1, sticky="e", padx=(8, 0))

        self.clear_stream_speed()

    def start_run(self, filename: str, enabled_stages: set[str] | None = None) -> None:
        self._running = True
        self._started_at = time.monotonic()
        self._current_file = filename
        self._current_stage_label = "Запуск"
        self.title_lbl.configure(text=f"{filename} · Подготовка…", text_color=TXT_MAIN)
        self.timer_lbl.configure(text="00:00", text_color=TXT_MAIN)
        self.pct_lbl.configure(text="0%")
        self.progress_bar.set(0.0, animate=False)
        self.stepper.reset(enabled_stages)
        self.clear_stream_speed()
        self._start_timers()

    def set_file(self, filename: str, enabled_stages: set[str] | None = None) -> None:
        self._current_file = filename
        self._current_stage_label = "Подготовка"
        self.title_lbl.configure(text=f"{filename} · Подготовка…")
        self.stepper.reset(enabled_stages)
        self.clear_stream_speed()

    def set_progress(self, frac: float) -> None:
        clamped = max(0.0, min(1.0, float(frac)))
        self.progress_bar.set(clamped)
        self.pct_lbl.configure(text=f"{int(round(clamped * 100))}%")

    def set_stage(self, stage_id: str, state: str, detail: str = "") -> None:
        self.stepper.set_stage(stage_id, state)
        if state == "active":
            label = dict(PIPELINE_STAGES).get(stage_id, stage_id)
            self._current_stage_label = label
            suffix = f" ({detail})" if detail else ""
            prefix = f"{self._current_file} · " if self._current_file else ""
            self.title_lbl.configure(text=f"{prefix}{label}{suffix}")

    def set_batch(self, label: str, batch_idx: int, batch_total: int, detail: str = "") -> None:
        prefix = f"{self._current_file} · " if self._current_file else ""
        extra = f" — {detail}" if detail else ""
        self.title_lbl.configure(text=f"{prefix}{label}: батч {batch_idx}/{batch_total}{extra}")

    def set_stream_speed(self, tok_per_sec: float, tokens: int, thinking: bool = False) -> None:
        mode = "Думает" if thinking else "Генерация"
        self.speed_pill.configure(
            text=f"⚡ {mode} · {tok_per_sec:.1f} ток/с ({tokens} ток.)",
            fg_color=INFO_BG,
            text_color=INFO_BLUE,
        )

    def clear_stream_speed(self) -> None:
        self.speed_pill.configure(
            text="ИИ: ожидание" if self._running else "Готов к работе",
            fg_color=BG_SUBTLE,
            text_color=TXT_SECOND,
        )

    def update_mini_stats(self, totals: dict) -> None:
        self.mini_stats_lbl.configure(
            text=(
                f"Абзацы {int(totals.get('paragraphs_fixed', 0))} · "
                f"Главы {int(totals.get('headings_found', 0))} · "
                f"OCR {int(totals.get('ocr_merged', 0))} · "
                f"Ссылки {int(totals.get('broken_links_removed', 0))}"
            )
        )

    def finish_run(self, stopped: bool = False) -> None:
        self._running = False
        self._stop_timers()
        if stopped:
            self.dot_lbl.configure(text_color=WARN_AMBER)
            self.title_lbl.configure(text=f"{self._current_file or 'Очередь'} · Остановлено")
            self.speed_pill.configure(text="Остановлено", fg_color=WARN_BG, text_color=WARN_AMBER)
        else:
            self.dot_lbl.configure(text_color=OK_GREEN)
            self.title_lbl.configure(text=f"{self._current_file or 'Очередь'} · Готово")
            self.pct_lbl.configure(text="100%")
            self.speed_pill.configure(text="Завершено ✓", fg_color=OK_BG, text_color=OK_GREEN)

    def reset(self) -> None:
        self._running = False
        self._stop_timers()
        self._current_file = ""
        self.dot_lbl.configure(text_color=TXT_SECOND)
        self.title_lbl.configure(text="Ожидание запуска")
        self.timer_lbl.configure(text="00:00", text_color=TXT_SECOND)
        self.pct_lbl.configure(text="0%")
        self.progress_bar.set(0.0, animate=False)
        self.stepper.reset()
        self.update_mini_stats({})
        self.clear_stream_speed()

    def _start_timers(self) -> None:
        self._stop_timers()
        self._schedule_tick()

    def _stop_timers(self) -> None:
        for attr in ("_timer_id", "_pulse_id"):
            tid = getattr(self, attr, None)
            if tid is not None:
                try:
                    self.after_cancel(tid)
                except Exception:
                    pass
                setattr(self, attr, None)

    def _schedule_tick(self) -> None:
        if self._stopped or not self._running:
            return
        try:
            if self.winfo_exists():
                self._timer_id = self.after(300, self._tick)
        except Exception:
            self._timer_id = None

    def _tick(self) -> None:
        self._timer_id = None
        if self._stopped or not self._running:
            return
        try:
            if not self.winfo_exists():
                return
            elapsed = max(0, int(time.monotonic() - self._started_at))
            mm, ss = divmod(elapsed, 60)
            self.timer_lbl.configure(text=f"{mm:02d}:{ss:02d}")
            self._pulse_idx = (self._pulse_idx + 1) % len(_PULSE_DOTS)
            self.dot_lbl.configure(text_color=_PULSE_DOTS[self._pulse_idx])
        except Exception:
            return
        self._schedule_tick()

    def stop(self) -> None:
        self._stopped = True
        self._running = False
        self._stop_timers()
        self.progress_bar.stop()
        self.stepper.stop()
