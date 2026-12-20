# -*- coding: utf-8 -*-
"""Диагностика Studio v2: лог-файл с ротацией, маскирование секретов и понятные ошибки API."""

from __future__ import annotations

import logging
import os
import platform
import re
import sys
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE_NAME = "fb2_repair_studio.log"
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 3
LOGGER_NAME = "fb2repair"

_SECRET_PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=\-]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}"), "sk-***"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{10,}"), "AIza***"),
    (re.compile(r"([?&](?:key|api_key|apikey|token)=)[^&\s\"']+", re.IGNORECASE), r"\1***"),
    (
        re.compile(
            r"((?:api[_-]?key|apikey|access[_-]?token|authorization)\s*[=:]\s*[\"']?)[^\"'\s,&}]+",
            re.IGNORECASE,
        ),
        r"\1***",
    ),
)

_known_secrets: set[str] = set()


def register_secret(value: str) -> None:
    """Запоминает точное значение ключа, чтобы маскировать его даже в нестандартном формате."""
    v = str(value or "").strip()
    if len(v) >= 6:
        _known_secrets.add(v)


def forget_secrets() -> None:
    _known_secrets.clear()


def mask_secrets(text) -> str:
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    for secret in sorted(_known_secrets, key=len, reverse=True):
        if secret in out:
            out = out.replace(secret, "***")
    return out


class MaskingFilter(logging.Filter):
    """Маскирует секреты в сообщении и в трассировке до записи в файл."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        record.msg = mask_secrets(msg)
        record.args = ()
        if record.exc_info:
            try:
                record.exc_text = mask_secrets("".join(traceback.format_exception(*record.exc_info)))
            except Exception:
                record.exc_text = "(трассировка скрыта)"
            record.exc_info = None
        return True


def get_logs_dir() -> Path:
    """Каталог журналов: %APPDATA%\\FB2RepairStudio\\logs."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "FB2RepairStudio" / "logs"
    return Path.home() / ".fb2_repair_studio" / "logs"


def get_log_file_path(logs_dir: Path | None = None) -> Path:
    return (Path(logs_dir) if logs_dir is not None else get_logs_dir()) / LOG_FILE_NAME


def setup_file_logging(logs_dir: Path | None = None) -> Path:
    """Подключает RotatingFileHandler (до 2 МБ, 3 копии) к логгеру движка. Повторный вызов безопасен."""
    target = get_log_file_path(logs_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    for h in list(logger.handlers):
        if getattr(h, "_fb2_diag", False):
            if Path(getattr(h, "baseFilename", "")) == target:
                return target
            remove_file_logging()
    handler = RotatingFileHandler(
        target,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler._fb2_diag = True  # type: ignore[attr-defined]
    handler.setLevel(logging.INFO)
    handler.addFilter(MaskingFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        logger.setLevel(logging.INFO)
    return target


def remove_file_logging() -> None:
    logger = logging.getLogger(LOGGER_NAME)
    for h in list(logger.handlers):
        if getattr(h, "_fb2_diag", False):
            logger.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Понятные сообщения об ошибках API
# ---------------------------------------------------------------------------

USER_ERROR_TEXT: dict[str, str] = {
    "auth": "Неверный API-ключ или нет доступа к модели. Проверьте ключ в Настройках → Подключение.",
    "payment": "На балансе провайдера недостаточно средств для этой модели. Пополните баланс или выберите другую модель.",
    "not_found": "Выбранная модель больше недоступна у провайдера. Обновите список моделей в настройках.",
    "rate_limit": "Превышен лимит запросов (часто бывает на бесплатных моделях). Снизьте параллельность до 1 или подождите минуту.",
    "timeout": "Сервер ИИ не отвечает. Проверьте интернет или убедитесь, что локальный сервер запущен.",
    "safety": "Провайдер отклонил часть текста из-за фильтра контента. Попробуйте другую модель, например DeepSeek или Qwen.",
    "unknown": "Не удалось получить ответ от сервера ИИ. Подробности записаны в журнал.",
}

_STATUS_KIND = {401: "auth", 403: "auth", 402: "payment", 404: "not_found", 429: "rate_limit"}
_STATUS_IN_TEXT_RE = re.compile(r"(?:HTTP\s+|status(?:_code)?[=:\s]+|\berror\s+)(4\d\d)\b", re.IGNORECASE)
_SAFETY_TOKENS = ("content_filter", "content filter", "safety", "blocked by", "sensitive", "moderation")
_TIMEOUT_TOKENS = ("timeout", "timed out", "connection", "connect", "refused", "unreachable", "name or service")


def classify_user_error(exc_or_text=None, status_code: int | None = None) -> dict:
    """Возвращает {kind, message, tech}: короткое русское сообщение и техническую деталь без секретов."""
    text = str(exc_or_text or "")
    status = status_code
    if status is None:
        status = getattr(exc_or_text, "status_code", None) or getattr(
            getattr(exc_or_text, "response", None), "status_code", None
        )
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    if status is None:
        m = _STATUS_IN_TEXT_RE.search(text)
        if m:
            status = int(m.group(1))

    low = text.lower()
    tname_raw = type(exc_or_text).__name__ if isinstance(exc_or_text, BaseException) else ""
    tname = tname_raw.lower()
    kind = _STATUS_KIND.get(status or 0)
    if kind is None:
        if "insufficient" in low or "баланс" in low or "payment" in low:
            kind = "payment"
        elif any(tok in low for tok in _SAFETY_TOKENS):
            kind = "safety"
        elif any(tok in tname or tok in low for tok in _TIMEOUT_TOKENS):
            kind = "timeout"
        elif "unauthorized" in low or "invalid_api_key" in low or "invalid api key" in low:
            kind = "auth"
        else:
            kind = "unknown"

    tech_raw = f"{tname_raw or 'Error'}: {text}" if text else (f"HTTP {status}" if status else "")
    return {
        "kind": kind,
        "message": USER_ERROR_TEXT[kind],
        "tech": mask_secrets(tech_raw)[:600],
    }


def format_user_error(exc_or_text=None, status_code: int | None = None) -> str:
    """Короткая строка для интерфейса; техническая деталь остаётся в журнале."""
    info = classify_user_error(exc_or_text, status_code=status_code)
    logging.getLogger(LOGGER_NAME).warning("Ошибка ИИ (%s): %s", info["kind"], info["tech"])
    return info["message"]


# ---------------------------------------------------------------------------
# Сведения о системе для обращения в поддержку (без ключей и имён файлов)
# ---------------------------------------------------------------------------

def build_system_info(*, app_version: str, provider_label: str, model: str, frozen: bool | None = None) -> str:
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    lines = [
        f"FB2 Repair Studio {app_version}",
        f"Сборка: {'EXE' if frozen else 'из исходников'}",
        f"ОС: {platform.system()} {platform.release()} ({platform.version()})",
        f"Python: {platform.python_version()}",
        f"Провайдер ИИ: {provider_label or 'не выбран'}",
        f"Модель: {model or 'не выбрана'}",
    ]
    return mask_secrets("\n".join(lines))
