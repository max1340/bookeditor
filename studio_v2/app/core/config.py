# -*- coding: utf-8 -*-
"""Конфигурация Studio: версия, настройки (%APPDATA%), пути данных."""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
from pathlib import Path

from . import i18n
from . import library as lib_store
from .formats import registry as fmt_registry
from .providers import catalog as aip
from .providers import model_prefs as mprefs

APP_NAME = "FB2 Repair Studio"
APP_VERSION = "2.21.6"
GITHUB_REPO = "max1340/bookeditor"


DEFAULT_BASE_URL = "http://127.0.0.1:1337/v1"

SERVER_PRESETS = (
    {"label": "Atomic Chat", "port": ":1337", "url": "http://127.0.0.1:1337/v1"},
    {"label": "LM Studio", "port": ":1234", "url": "http://127.0.0.1:1234/v1"},
    {"label": "Ollama", "port": ":11434", "url": "http://127.0.0.1:11434/v1"},
)

CURRENT_SETTINGS_VERSION = 3

# Когда показывать окно «Данные книги» по кнопке «Сохранить»:
# "unverified" — пока паспорт книги не подтверждён пользователем (1 раз на книгу, по умолчанию);
# "always" — при каждом сохранении; "off" — не спрашивать.
METADATA_REVIEW_MODES = ("unverified", "always", "off")


def normalize_metadata_review_mode(raw, default: str = "unverified") -> str:
    """Режим окна «Данные книги»; прежнее ``ask`` (v2) — это ``unverified``."""
    mode = str(raw or "").strip().lower()
    if mode == "ask":
        return "unverified"
    return mode if mode in METADATA_REVIEW_MODES else default

DEFAULT_SETTINGS_V2 = {
    "active_provider": "local",
    "providers": aip.default_providers_config(),
    "base_url": DEFAULT_BASE_URL,
    "api_key": "",
    "model": "",
    "openrouter_provider": "",
    "openrouter_provider_name": "",
    "openrouter_allow_fallbacks": False,
    "use_ai": True,
    "timeout": 120,
    "batch_char_budget": 0,   # 0 = авто по провайдеру; иначе 1000…20000
    "batch_size": 0,          # 0 = авто-предел абзацев; иначе 0…120
    "auto_connect": True,
    "fast_no_think": True,
    "proofread_mode": "smart",
    "verify_review_edits": True,
    "ai_concurrency": 0,      # 0 = авто по провайдеру; иначе 0…16
    "max_parallel_books": 0,  # 0 = авто (free/локальная — 1, платная — до 2); иначе 1…3 книг одновременно
    "custom_dictionary": [],
    "save_mode": "library",
    # Формат готовых книг по умолчанию: "fb2" | "epub" | "azw3" (у каждой книги можно переопределить).
    "output_format": fmt_registry.DEFAULT_OUTPUT_FORMAT,
    # EPUB → EPUB без пересборки через FB2: правки вносятся прямо в исходный архив.
    "epub_native": True,
    "library_dir": str(lib_store.get_default_library_output_dir()),
    "backup_source": True,
    "check_updates_on_start": True,
    "ai_arbiter_enabled": True,
    "queue_collapsed_groups": ["done"],  # свёрнутые группы очереди (по умолчанию «Готово»)
    "queue_sort": "auto",     # порядок очереди: "auto" (по статусу) | "added" (как добавлено)
    "library_view": "list",   # вид библиотеки: "list" (плотный список) | "grid" (сетка обложек)
    # Паспорт книги один (v3): правка названия/автора/серии всегда пишется в файл книги.
    # Ключ оставлен ради совместимости со старыми клиентами и всегда равен True.
    "metadata_write_to_file": True,
    "auto_normalize_authors": False,  # автоматически объединять очевидные дубли авторов при добавлении книг
    # Окно «Данные книги» по кнопке «Сохранить»: см. METADATA_REVIEW_MODES.
    "metadata_review_on_save": "unverified",
    # Фоновая ИИ-проверка названий/авторов пачки при добавлении в очередь (сам аудит — этап 3).
    "auto_audit_queue_metadata": True,
    # Поиск недостающего автора в интернете (поисковик и книжные каталоги). Не зависит от ИИ:
    # по сети уходят название книги и, если известен, автор — текст книги не отправляется.
    "metadata_web_lookup": True,
    # Системное уведомление о завершении пачки (только когда окно не в фокусе) и звук к нему.
    "notify_on_finish": True,
    "notify_sound": False,
    # Выбор пользователя в списке моделей: {"<provider_id>": {"pinned": [ids], "hidden": [ids]}}.
    # Пусто = список как в каталоге (рекомендуемые по умолчанию).
    "model_prefs": {},
    "ui_lang": "ru",
    "settings_version": CURRENT_SETTINGS_VERSION,
}


def _raw_settings_version(raw: dict) -> int:
    """Версия сохранённых настроек; отсутствие поля трактуем как v1."""
    if not isinstance(raw, dict):
        return 1
    raw_ver = raw.get("settings_version")
    if raw_ver is None:
        return 1
    try:
        return int(raw_ver)
    except (TypeError, ValueError):
        return 1


def _sanitize_char_budget(raw_val, default: int = 0) -> int:
    """Бюджет символов: 0 (авто) либо 1000…20000."""
    try:
        val = int(raw_val)
    except (TypeError, ValueError):
        return default
    if val <= 0:
        return 0
    if val < 1000:
        return 1000
    if val > 20000:
        return 20000
    return val


def _coerce_bool(raw_val, default: bool = False) -> bool:
    """Мягко приводит значение к bool, не падая на мусоре."""
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, (int, float)):
        return bool(raw_val)
    if isinstance(raw_val, str):
        s = raw_val.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off", ""):
            return False
    return default


def get_user_settings_path(legacy_dir: Path | None = None) -> Path:
    """Возвращает путь %APPDATA%\\FB2RepairStudio\\settings.json с одноразовой миграцией."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        target = Path(appdata) / "FB2RepairStudio" / "settings.json"
    else:
        target = Path.home() / ".fb2_repair_studio" / "settings.json"

    if not target.exists() and legacy_dir is not None:
        legacy_file = Path(legacy_dir) / "settings.json"
        if legacy_file.is_file():
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(legacy_file, target)
            except OSError:
                pass
    return target


def get_checkpoints_dir() -> Path:
    """Возвращает каталог чекпоинтов корректуры в %APPDATA%."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "FB2RepairStudio" / "checkpoints"
    return Path.home() / ".fb2_repair_studio" / "checkpoints"


class SettingsStoreV2:
    """Чтение и запись настроек Studio v2 (при path=None — только в памяти для тестов)."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else None
        self._data = copy.deepcopy(DEFAULT_SETTINGS_V2)

    @staticmethod
    def _sanitize(raw: dict) -> dict:
        out = copy.deepcopy(DEFAULT_SETTINGS_V2)
        if not isinstance(raw, dict):
            return out

        has_providers = isinstance(raw.get("providers"), dict)
        raw_providers = raw.get("providers") if has_providers else {}
        providers_clean = aip.default_providers_config()

        for pid in aip.PROVIDER_ORDER:
            src_p = raw_providers.get(pid) if isinstance(raw_providers.get(pid), dict) else {}
            p_url = str(src_p.get("base_url") or providers_clean[pid]["base_url"]).strip()
            p_url = aip.normalize_provider_url(pid, p_url)
            p_key = str(src_p.get("api_key") or "").strip()
            p_model = str(src_p.get("model") or "").strip()
            is_loc = aip.get_provider_def(pid).get("is_local", False)
            p_cache = aip.strip_recommended(
                aip.sanitize_models_cache(src_p.get("models_cache") or [], is_local=is_loc),
                pid,
            )
            providers_clean[pid] = {
                "base_url": p_url,
                "api_key": p_key,
                "model": p_model,
                "models_cache": p_cache,
            }

        raw_active = str(raw.get("active_provider") or "").strip().lower()
        if raw_active in aip.PROVIDER_ORDER:
            active_pid = raw_active
        else:
            active_pid = aip.infer_provider_from_url(str(raw.get("base_url") or ""))
            if active_pid not in aip.PROVIDER_ORDER:
                active_pid = "local"

        # Миграция старого settings.json (без блока providers) и синхронизация активного провайдера
        if not has_providers:
            if "base_url" in raw:
                providers_clean[active_pid]["base_url"] = aip.normalize_provider_url(
                    active_pid, str(raw.get("base_url") or "")
                )
            if "api_key" in raw:
                providers_clean[active_pid]["api_key"] = str(raw.get("api_key") or "").strip()
            if "model" in raw:
                providers_clean[active_pid]["model"] = str(raw.get("model") or "").strip()
        else:
            if "base_url" in raw and str(raw.get("base_url") or "").strip():
                providers_clean[active_pid]["base_url"] = aip.normalize_provider_url(
                    active_pid, str(raw.get("base_url") or "")
                )
            if "api_key" in raw:
                providers_clean[active_pid]["api_key"] = str(raw.get("api_key") or "").strip()
            if "model" in raw:
                providers_clean[active_pid]["model"] = str(raw.get("model") or "").strip()

        out["active_provider"] = active_pid
        out["providers"] = providers_clean
        out["base_url"] = providers_clean[active_pid]["base_url"]
        out["api_key"] = providers_clean[active_pid]["api_key"]
        out["model"] = providers_clean[active_pid]["model"]

        # Выбор провайдера-хоста OpenRouter (tag эндпоинта; "" = «Авто»)
        raw_or_tag = raw.get("openrouter_provider")
        if raw_or_tag is None:
            out["openrouter_provider"] = ""
        elif isinstance(raw_or_tag, str):
            out["openrouter_provider"] = raw_or_tag.strip().lower()
        else:
            out["openrouter_provider"] = ""
        raw_or_name = raw.get("openrouter_provider_name")
        if isinstance(raw_or_name, str):
            out["openrouter_provider_name"] = raw_or_name.strip()
        else:
            out["openrouter_provider_name"] = ""
        if "openrouter_allow_fallbacks" in raw:
            out["openrouter_allow_fallbacks"] = _coerce_bool(raw.get("openrouter_allow_fallbacks"), False)

        if "use_ai" in raw:
            out["use_ai"] = bool(raw.get("use_ai"))
        if "auto_connect" in raw:
            out["auto_connect"] = bool(raw.get("auto_connect"))
        if "fast_no_think" in raw:
            out["fast_no_think"] = bool(raw.get("fast_no_think"))
        if "proofread_mode" in raw:
            mode = str(raw.get("proofread_mode") or "smart").strip().lower()
            out["proofread_mode"] = mode if mode in ("smart", "full") else "smart"
        if "verify_review_edits" in raw:
            out["verify_review_edits"] = bool(raw.get("verify_review_edits"))
        if "save_mode" in raw:
            sm = str(raw.get("save_mode") or "library").strip().lower()
            out["save_mode"] = sm if sm in ("library", "sidecar", "overwrite") else "library"
        if "output_format" in raw:
            out["output_format"] = fmt_registry.normalize_output_format(raw.get("output_format"))
        if "epub_native" in raw:
            out["epub_native"] = _coerce_bool(raw.get("epub_native"), True)
        if "library_dir" in raw:
            ld = str(raw.get("library_dir") or "").strip()
            out["library_dir"] = ld if ld else str(lib_store.get_default_library_output_dir())
        if "backup_source" in raw:
            out["backup_source"] = bool(raw.get("backup_source"))
        if "check_updates_on_start" in raw:
            out["check_updates_on_start"] = bool(raw.get("check_updates_on_start"))
        if "ai_arbiter_enabled" in raw:
            out["ai_arbiter_enabled"] = bool(raw.get("ai_arbiter_enabled"))
        if "library_view" in raw:
            lv = str(raw.get("library_view") or "list").strip().lower()
            out["library_view"] = lv if lv in ("list", "grid") else "list"
        if "queue_collapsed_groups" in raw:
            cg = raw.get("queue_collapsed_groups")
            known = ("review", "active", "attention", "queued", "draft", "done")
            out["queue_collapsed_groups"] = [g for g in known if isinstance(cg, (list, tuple)) and g in cg]
        if "queue_sort" in raw:
            qs = str(raw.get("queue_sort") or "auto").strip().lower()
            out["queue_sort"] = qs if qs in ("auto", "added") else "auto"
        # v3: запись паспорта в файл больше не выключается (старое False мигрирует к True).
        out["metadata_write_to_file"] = True
        if "auto_normalize_authors" in raw:
            out["auto_normalize_authors"] = bool(raw.get("auto_normalize_authors"))
        if "metadata_review_on_save" in raw:
            out["metadata_review_on_save"] = normalize_metadata_review_mode(raw.get("metadata_review_on_save"))
        if "auto_audit_queue_metadata" in raw:
            out["auto_audit_queue_metadata"] = _coerce_bool(raw.get("auto_audit_queue_metadata"), True)
        if "metadata_web_lookup" in raw:
            out["metadata_web_lookup"] = _coerce_bool(raw.get("metadata_web_lookup"), True)
        if "notify_on_finish" in raw:
            out["notify_on_finish"] = _coerce_bool(raw.get("notify_on_finish"), True)
        if "notify_sound" in raw:
            out["notify_sound"] = _coerce_bool(raw.get("notify_sound"), False)
        if "model_prefs" in raw:
            out["model_prefs"] = mprefs.sanitize_model_prefs(raw.get("model_prefs"))
        if "ui_lang" in raw:
            raw_lang = str(raw.get("ui_lang") or "").strip().lower()
            out["ui_lang"] = "en" if raw_lang.startswith("en") else "ru"
        else:
            # Язык ещё не выбран (первый запуск / настройки от версии без языка): язык системы.
            out["ui_lang"] = i18n.detect_system_lang()
        migrating_v1 = _raw_settings_version(raw) < 2
        try:
            c_val = int(raw.get("ai_concurrency", out["ai_concurrency"]))
            out["ai_concurrency"] = max(0, min(16, c_val))
        except (TypeError, ValueError):
            pass
        try:
            mp_val = int(raw.get("max_parallel_books", out["max_parallel_books"]))
            out["max_parallel_books"] = max(0, min(3, mp_val))
        except (TypeError, ValueError):
            pass
        if "custom_dictionary" in raw:
            raw_dict = raw.get("custom_dictionary")
            cleaned_terms: list[str] = []
            if isinstance(raw_dict, list):
                for term in raw_dict:
                    t = " ".join(str(term or "").split()).strip()
                    if t and t not in cleaned_terms:
                        cleaned_terms.append(t)
                        if len(cleaned_terms) >= 500:
                            break
            out["custom_dictionary"] = cleaned_terms
        try:
            t_val = int(raw.get("timeout", out["timeout"]))
            out["timeout"] = max(15, min(600, t_val))
        except (TypeError, ValueError):
            pass
        try:
            b_val = int(raw.get("batch_size", out["batch_size"]))
            out["batch_size"] = max(0, min(120, b_val))
        except (TypeError, ValueError):
            pass
        # Миграция v1 -> v2: старое дефолтное batch_size=25 было жёстким лимитом,
        # теперь это «авто» (0). Явно изменённые пользователем значения сохраняем.
        if migrating_v1 and out["batch_size"] == 25:
            out["batch_size"] = 0
        out["batch_char_budget"] = _sanitize_char_budget(
            raw.get("batch_char_budget", out["batch_char_budget"]),
            default=out["batch_char_budget"],
        )
        out["settings_version"] = CURRENT_SETTINGS_VERSION
        return out

    def _write(self, data: dict) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def load(self) -> dict:
        if self.path is not None and self.path.is_file():
            try:
                parsed = json.loads(self.path.read_text(encoding="utf-8"))
                # v1 → v2 переписывает файл сразу; v2 → v3 (режим окна «Данные книги», запись
                # паспорта в файл) применяется при чтении и попадает на диск при следующем сохранении.
                needs_migration = _raw_settings_version(parsed) < 2
                self._data = self._sanitize(parsed)
                if needs_migration:
                    self._write(self._data)
                return copy.deepcopy(self._data)
            except Exception:
                pass
        self._data = copy.deepcopy(DEFAULT_SETTINGS_V2)
        if self.path is not None:
            # Нет файла настроек (свежая установка): язык интерфейса — по системе.
            self._data["ui_lang"] = i18n.detect_system_lang()
        return copy.deepcopy(self._data)

    def save(self, patch: dict) -> dict:
        p = dict(patch or {})
        merged = copy.deepcopy(self._data)
        prev_active = str(merged.get("active_provider") or "local").strip().lower()
        new_active = str(p.get("active_provider") or prev_active).strip().lower()
        if new_active not in aip.PROVIDER_ORDER:
            new_active = prev_active

        if "providers" in p and isinstance(p["providers"], dict):
            cur_provs = merged.get("providers") or aip.default_providers_config()
            for pid, pval in p["providers"].items():
                if pid in cur_provs and isinstance(pval, dict):
                    updated = dict(cur_provs[pid])
                    updated.update(pval)
                    cur_provs[pid] = updated
            merged["providers"] = cur_provs
            p.pop("providers", None)

        # model_prefs сливается по провайдерам: {"<pid>": {...}} заменяет запись
        # провайдера, {"<pid>": None} сбрасывает её; остальные провайдеры не трогаются.
        if "model_prefs" in p:
            raw_prefs = p.pop("model_prefs")
            if isinstance(raw_prefs, dict):
                cur_prefs = dict(merged.get("model_prefs") or {})
                for pid, pval in raw_prefs.items():
                    key = str(pid or "").strip().lower()
                    if pval is None:
                        cur_prefs.pop(key, None)
                    elif isinstance(pval, dict):
                        cur_prefs[key] = pval
                merged["model_prefs"] = cur_prefs

        merged.update(p)

        # Если сменили active_provider без явной передачи top-level полей, подставляем их из нового провайдера
        if new_active != prev_active:
            target_p = (merged.get("providers") or {}).get(new_active) or {}
            if "base_url" not in p:
                merged["base_url"] = target_p.get("base_url") or aip.get_provider_def(new_active)["default_url"]
            if "api_key" not in p:
                merged["api_key"] = target_p.get("api_key", "")
            if "model" not in p:
                merged["model"] = target_p.get("model", "")

        self._data = self._sanitize(merged)
        self._write(self._data)
        return copy.deepcopy(self._data)
