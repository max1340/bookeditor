# -*- coding: utf-8 -*-
"""Единый каталог пользовательских сообщений Studio v2.

Формула ошибки: что случилось → почему (если известно) → что сделать дальше.
Технические детали (исключение, путь, хеш, HTTP-код) в текст для человека не
попадают: они уходят в ``detail`` и в журнал.

Модуль — чистые данные и функции: без webview/clr/tkinter, без HTTP и без
импортов ``app.server`` / ``app.desktop``. Им пользуются server и desktop, а
фронтенд получает готовые строки (``message``/``hint``) и машинный ``code``.
"""

from __future__ import annotations

from typing import Any

from .i18n import normalize_lang

# code -> (текст, подсказка «что делать»)
_CATALOG: dict[str, tuple[str, str]] = {
    # --- импорт файлов ---
    "unsupported_extension": (
        "Этот формат не поддерживается.",
        "Подходят FB2, EPUB, DOCX, TXT, HTML и RTF.",
    ),
    "empty_file": ("Файл пустой — в нём нет текста.", "Выберите другой файл."),
    "empty_content": ("В файле не нашлось текста книги.", "Проверьте, что файл не пустой и не повреждён."),
    "is_directory": ("Это папка, а не файл.", "Используйте кнопку «Папка…», чтобы добавить все книги из неё."),
    "locked": ("Файл занят или к нему нет доступа.", "Закройте программу, которая его использует, и попробуйте ещё раз."),
    "unreadable": ("Файл не найден или недоступен.", "Возможно, его переместили или удалили."),
    "not_found": ("Файл не найден.", "Возможно, его переместили или удалили."),
    "too_large": ("Файл слишком большой для обработки.", "Разделите книгу на части или выберите другой файл."),
    "bad_zip": ("Архив повреждён.", "Скачайте или скопируйте книгу заново."),
    "bad_xml": ("Файл повреждён: структура книги не читается.", "Попробуйте открыть его в другой программе или скачать заново."),
    "drm_protected": ("Книга защищена от копирования.", "Приложение не работает с защищёнными файлами."),
    "opf_parse_failed": ("Не удалось прочитать состав EPUB-книги.", "Проверьте, что файл не повреждён."),
    "load_failed": ("Не удалось открыть книгу.", "Подробности записаны в журнал."),
    "duplicate_in_queue": ("Эта книга уже в очереди.", ""),
    "duplicate_in_library": ("Эта книга уже есть в библиотеке.", "Откройте её из библиотеки."),
    "unexpected_error": ("Не удалось добавить книгу.", "Подробности записаны в журнал."),
    "scan_depth_limit": ("Папка слишком глубоко вложена — часть файлов пропущена.", "Выберите папку поближе к книгам."),
    "library_index_unavailable": (
        "Не удалось сверить книгу с библиотекой.",
        "Дубликаты не проверены, книга добавлена в очередь.",
    ),
    "invalid_path": ("Неверный путь к папке.", "Выберите папку заново."),
    "permission_denied": ("Нет доступа к папке.", "Выберите другую папку или проверьте права доступа."),
    "not_directory": ("Это не папка.", "Выберите папку, а не файл."),
    # --- обработка и сохранение ---
    "preview_failed": ("Не удалось показать правки этой книги.", "Подробности записаны в журнал."),
    "open_file_failed": ("Не удалось открыть файл.", "Проверьте, что он не перемещён и не удалён."),
    "save_failed": ("Не удалось сохранить книгу.", "Проверьте свободное место и доступ к папке."),
    "xsd_invalid": (
        "Автоматически исправить структуру книги не удалось.",
        "Исходный файл не изменён. Черновик и отчёт сохранены рядом.",
    ),
    "library_save_failed": ("Книга обработана, но не попала в библиотеку.", "Подробности записаны в журнал."),
    # --- сеть и локальный сервер ---
    "local_server_unreachable": (
        "Нет связи с приложением.",
        "Подождите несколько секунд — оно переподключается. Если не помогло, перезапустите программу.",
    ),
    "request_failed": ("Приложение не смогло выполнить действие.", "Подробности записаны в журнал."),
    "internal": ("Внутренняя ошибка приложения.", "Подробности записаны в журнал. Если повторяется, перезапустите программу."),
    # --- ИИ / провайдеры ---
    "ai_auth": ("Неверный API-ключ или нет доступа к модели.", "Проверьте ключ в Настройках → Подключение."),
    "ai_payment": ("На балансе провайдера недостаточно средств для этой модели.", "Пополните баланс или выберите другую модель."),
    "ai_not_found": ("Выбранная модель больше недоступна у провайдера.", "Обновите список моделей в настройках."),
    "ai_rate_limit": (
        "Превышен лимит запросов (часто бывает на бесплатных моделях).",
        "Снизьте параллельность до 1 или подождите минуту.",
    ),
    "ai_unreachable": (
        "Сервер ИИ не отвечает.",
        "Проверьте интернет или убедитесь, что локальный сервер запущен.",
    ),
    "ai_safety": (
        "Провайдер отклонил часть текста из-за фильтра контента.",
        "Попробуйте другую модель, например DeepSeek или Qwen.",
    ),
    "ai_unknown": ("Не удалось получить ответ от сервера ИИ.", "Подробности записаны в журнал."),
    "ai_degraded_offline": (
        "Сервер ИИ не ответил — книга обработана без ИИ.",
        "Исправлены символы, разметка и типографика. Проверьте подключение и запустите вычитку ещё раз.",
    ),
    "ai_degraded_timeout": (
        "Связь с ИИ прервалась — книга обработана без ИИ.",
        "Увеличьте время ожидания в Настройках → Расширенные.",
    ),
    "ai_degraded_rate_limit": (
        "Провайдер ограничил запросы — книга обработана без ИИ или вычитана не полностью.",
        "Повторите позже или выберите другую модель. У бесплатных моделей жёсткие лимиты: снизьте параллельность до 1.",
    ),
    "ai_degraded_quota": (
        "Дневной лимит бесплатной модели исчерпан — книга обработана без ИИ или вычитана не полностью.",
        "Продолжить завтра, выбрать другую модель или платный тариф. «Повторить с ИИ» продолжит вычитку с места остановки.",
    ),
    "ai_degraded_credits": (
        "У провайдера закончились кредиты или квота — книга обработана без ИИ или вычитана не полностью.",
        "Пополните баланс, выберите другую модель или продолжите позже. «Повторить с ИИ» продолжит с места остановки.",
    ),
    # --- обновление ---
    "update_check_failed": ("Не удалось проверить обновления.", "Проверьте интернет и повторите."),
    "update_no_asset": ("Для этой версии нет подходящего установщика.", "Скачайте обновление со страницы релиза."),
    "update_download_failed": ("Не удалось скачать обновление.", "Проверьте интернет и нажмите «Повторить»."),
    "update_checksum_missing": ("Не удалось получить контрольную сумму обновления.", "Повторите загрузку позже."),
    "update_checksum_mismatch": (
        "Контрольная сумма скачанного файла не совпала.",
        "Файл удалён. Нажмите «Повторить» — он скачается заново.",
    ),
    "update_package_corrupt": (
        "Скачанный пакет обновления повреждён.",
        "Файл удалён. Нажмите «Повторить» — он скачается заново.",
    ),
    "update_installer_failed": ("Не удалось запустить установщик обновления.", "Скачайте обновление со страницы релиза."),
    "update_install_deferred": (
        "Установка пока отложена.",
        "Дождитесь окончания обработки или сохраните правки книги и повторите установку.",
    ),
    "update_wrong_mode": (
        "Этот установщик подходит только для обычной (установленной) версии программы.",
        "Для портативной версии скачайте архив win64.zip.",
    ),
    "update_cancelled": ("Загрузка обновления отменена.", ""),
    # --- хосты (эндпоинты) OpenRouter ---
    "openrouter_bad_model_id": (
        "Неверный идентификатор модели OpenRouter.",
        "Укажите его в формате автор/модель, например deepseek/deepseek-chat.",
    ),
    "openrouter_model_not_found": (
        "Такой модели нет в OpenRouter.",
        "Проверьте идентификатор модели или выберите другую в Настройках.",
    ),
    "openrouter_auth": (
        "OpenRouter отклонил запрос: ключ неверный или нет доступа.",
        "Проверьте API-ключ OpenRouter в Настройках → Подключение.",
    ),
    "openrouter_timeout": (
        "OpenRouter не ответил вовремя.",
        "Повторите через минуту или увеличьте время ожидания в Настройках → Расширенные.",
    ),
    "openrouter_unreachable": ("Нет связи с OpenRouter.", "Проверьте интернет и повторите попытку."),
    "openrouter_endpoints_failed": (
        "Не удалось получить список провайдеров этой модели в OpenRouter.",
        "Повторите попытку позже или выберите другую модель.",
    ),
}

# code -> (текст, подсказка «что делать») — English
_CATALOG_EN: dict[str, tuple[str, str]] = {
    # --- import files ---
    "unsupported_extension": (
        "This format is not supported.",
        "Supported formats: FB2, EPUB, DOCX, TXT, HTML, and RTF.",
    ),
    "empty_file": ("The file is empty — it contains no text.", "Choose another file."),
    "empty_content": ("No book text was found in the file.", "Make sure the file is not empty or corrupted."),
    "is_directory": ("A folder was provided instead of a file.", "Use the “Folder…” button to add all books from it."),
    "locked": ("The file is in use or cannot be accessed.","Close the program using it and try again."),
    "unreadable": ("File not found or inaccessible.", "It may have been moved or deleted."),
    "not_found": ("File not found.", "It may have been moved or deleted."),
    "too_large": ("The file is too large to process.", "Split the book into parts or choose another file."),
    "bad_zip": ("The archive is corrupted.", "Download or copy the book again."),
    "bad_xml": ("The file is corrupted: book structure cannot be read.", "Try opening it in another app or downloading it again."),
    "drm_protected": ("This book is copy-protected.", "The app cannot open DRM-protected files."),
    "opf_parse_failed": ("Could not read EPUB package metadata.", "Check that the file is not corrupted."),
    "load_failed": ("Could not open the book.", "Details have been written to the log."),
    "duplicate_in_queue": ("This book is already in the queue.", ""),
    "duplicate_in_library": ("This book is already in your library.", "Open it from the library."),
    "unexpected_error": ("Could not add the book.", "Details have been written to the log."),
    "scan_depth_limit": ("Folder is nested too deeply — some files were skipped.", "Choose a folder closer to the books."),
    "library_index_unavailable": (
        "Could not check the book against the library.",
        "Duplicates were not checked; the book was added to the queue.",
    ),
    "invalid_path": ("Invalid folder path.", "Choose the folder again."),
    "permission_denied": ("No access to the folder.", "Choose another folder or check permissions."),
    "not_directory": ("This is not a folder.", "Select a folder, not a file."),
    # --- processing and saving ---
    "preview_failed": ("Could not display edits for this book.", "Details have been written to the log."),
    "open_file_failed": ("Could not open the file.", "Check that it has not been moved or deleted."),
    "save_failed": ("Could not save the book.", "Check free disk space and folder permissions."),
    "xsd_invalid": (
        "Could not automatically fix the book structure.",
        "The original file is unchanged. A draft and report were saved alongside it.",
    ),
    "library_save_failed": ("The book was processed, but could not be added to the library.", "Details have been written to the log."),
    # --- network and local server ---
    "local_server_unreachable": (
        "Lost connection to the app.",
        "Wait a few seconds while it reconnects. If that fails, restart the app.",
    ),
    "request_failed": ("The app could not complete the action.", "Details have been written to the log."),
    "internal": ("Internal app error.", "Details have been written to the log. If it keeps happening, restart the app."),
    # --- AI / providers ---
    "ai_auth": ("Invalid API key or no access to the model.", "Check your key in Settings → Connection."),
    "ai_payment": ("Insufficient provider balance for this model.", "Top up your balance or choose another model."),
    "ai_not_found": ("The selected model is no longer available from this provider.", "Refresh the model list in Settings."),
    "ai_rate_limit": (
        "Rate limit exceeded (common on free models).",
        "Lower concurrency to 1 or wait a minute.",
    ),
    "ai_unreachable": (
        "AI server is not responding.",
        "Check your internet connection or make sure your local server is running.",
    ),
    "ai_safety": (
        "The provider rejected part of the text due to a content filter.",
        "Try another model, such as DeepSeek or Qwen.",
    ),
    "ai_unknown": ("Could not get a response from the AI server.", "Details have been written to the log."),
    "ai_degraded_offline": (
        "AI server did not respond — the book was processed without AI.",
        "Characters, markup, and typography were fixed. Check your connection and run proofreading again.",
    ),
    "ai_degraded_timeout": (
        "AI connection timed out — the book was processed without AI.",
        "Increase the timeout in Settings → Advanced.",
    ),
    "ai_degraded_rate_limit": (
        "The provider rate-limited requests — the book was processed without AI or only partly proofread.",
        "Try again later or pick another model. Free models have strict limits: set concurrency to 1.",
    ),
    "ai_degraded_quota": (
        "The free model's daily limit is used up — the book was processed without AI or only partly proofread.",
        "Continue tomorrow, pick another model, or switch to a paid plan. Use “Retry with AI” — proofreading resumes where it stopped.",
    ),
    "ai_degraded_credits": (
        "The provider reports no credits or quota left — the book was processed without AI or only partly proofread.",
        "Top up the balance, pick another model, or continue later. “Retry with AI” resumes where it stopped.",
    ),
    # --- updates ---
    "update_check_failed": ("Could not check for updates.", "Check your internet connection and try again."),
    "update_no_asset": ("No compatible installer found for this version.", "Download the update from the release page."),
    "update_download_failed": ("Could not download the update.", "Check your internet connection and click Retry."),
    "update_checksum_missing": ("Could not get the update checksum.", "Try downloading again later."),
    "update_checksum_mismatch": (
        "Downloaded file checksum did not match.",
        "The file was deleted. Click Retry to download it again.",
    ),
    "update_package_corrupt": (
        "The downloaded update package is corrupted.",
        "The file was deleted. Click Retry to download it again.",
    ),
    "update_installer_failed": ("Could not launch the update installer.", "Download the update from the release page."),
    "update_install_deferred": (
        "Installation is deferred for now.",
        "Wait for processing to finish or save your book edits and try again.",
    ),
    "update_wrong_mode": (
        "This installer is for the installed version only.",
        "For the portable build, download the win64.zip archive.",
    ),
    "update_cancelled": ("Update download cancelled.", ""),
    # --- OpenRouter endpoints ---
    "openrouter_bad_model_id": (
        "Invalid OpenRouter model ID.",
        "Specify the model as author/slug, e.g. deepseek/deepseek-chat.",
    ),
    "openrouter_model_not_found": (
        "Model not found on OpenRouter.",
        "Check the model ID or choose another model in Settings.",
    ),
    "openrouter_auth": (
        "OpenRouter rejected the request: invalid key or no access.",
        "Check your OpenRouter API key in Settings → Connection.",
    ),
    "openrouter_timeout": (
        "OpenRouter did not respond in time.",
        "Try again in a minute or increase the timeout in Settings → Advanced.",
    ),
    "openrouter_unreachable": ("Cannot reach OpenRouter.", "Check your internet connection and try again."),
    "openrouter_endpoints_failed": (
        "Could not load the list of providers for this OpenRouter model.",
        "Try again later or choose another model.",
    ),
}

# Единые подписи статусов книги в очереди (сервер, карточки, экран результата).
STATUS_LABELS: dict[str, str] = {
    "pending": "В очереди",
    "running": "В работе",
    "stopped": "Приостановлено",
    "done": "Готово",
    "error": "Ошибка",
}

STATUS_LABELS_EN: dict[str, str] = {
    "pending": "Queued",
    "running": "Running",
    "stopped": "Paused",
    "done": "Ready",
    "error": "Error",
}

# Причины, по которым книга не попала в очередь, для коротких подписей.
IMPORT_KIND_LABELS: dict[str, str] = {
    "rejected": "Не добавлено",
    "skipped": "Уже есть",
    "error": "Ошибка",
    "warning": "Замечание",
}

IMPORT_KIND_LABELS_EN: dict[str, str] = {
    "rejected": "Skipped",
    "skipped": "Already added",
    "error": "Error",
    "warning": "Warning",
}


def status_label(status: str, default: str | None = None, *, lang: str = "ru") -> str:
    """Единый источник подписи статуса книги."""
    table = STATUS_LABELS_EN if normalize_lang(lang) == "en" else STATUS_LABELS
    return table.get(str(status or ""), default if default is not None else table["pending"])


def known(code: str) -> bool:
    return str(code or "") in _CATALOG


def describe(code: str, *, lang: str = "ru", **fmt: Any) -> dict:
    """Возвращает {code, message, hint} для кода; неизвестный код → «internal»."""
    key = str(code or "")
    if key not in _CATALOG:
        key = "internal"
    catalog = _CATALOG_EN if normalize_lang(lang) == "en" else _CATALOG
    text, hint = catalog.get(key) or _CATALOG[key]
    if fmt:
        try:
            text = text.format(**fmt)
            hint = hint.format(**fmt)
        except (KeyError, IndexError, ValueError):
            pass
    return {"code": key, "message": text, "hint": hint}


def full_text(code: str, *, lang: str = "ru", **fmt: Any) -> str:
    """Сообщение и подсказка одной строкой — для тостов и подписей."""
    d = describe(code, lang=lang, **fmt)
    return f"{d['message']} {d['hint']}".strip()


def user_error(code: str, *, detail: str | None = None, lang: str = "ru", **fmt: Any) -> dict:
    """Стандартный ответ-ошибка API.

    ``message`` и ``hint`` — для человека; ``detail`` — техническая причина
    (в интерфейсе показывается только под «Подробности»). Поле ``message``
    сохранено для обратной совместимости с прежними контрактами.
    """
    d = describe(code, lang=lang, **fmt)
    out: dict[str, Any] = {"ok": False, "code": d["code"], "message": d["message"], "hint": d["hint"]}
    if detail:
        out["detail"] = str(detail)
    return out


AI_KIND_TO_CODE = {
    "auth": "ai_auth",
    "payment": "ai_payment",
    "not_found": "ai_not_found",
    "rate_limit": "ai_rate_limit",
    "timeout": "ai_unreachable",
    "safety": "ai_safety",
    "unknown": "ai_unknown",
}

__all__ = [
    "STATUS_LABELS",
    "STATUS_LABELS_EN",
    "IMPORT_KIND_LABELS",
    "IMPORT_KIND_LABELS_EN",
    "AI_KIND_TO_CODE",
    "status_label",
    "known",
    "describe",
    "full_text",
    "user_error",
]
