# -*- coding: utf-8 -*-
"""Backend internationalization (ru / en) for FB2 Repair Studio v2.

Pure stdlib module: no webview/clr/tkinter/HTTP or app.server/app.desktop imports.
"""

from __future__ import annotations

from typing import Any

SUPPORTED_LANGS: tuple[str, ...] = ("ru", "en")
DEFAULT_LANG: str = "ru"


def normalize_lang(lang: str | None) -> str:
    """Normalize language code to ``'ru'`` or ``'en'`` (default ``'ru'``)."""
    raw = str(lang or "").strip().lower()
    if raw.startswith("en"):
        return "en"
    return DEFAULT_LANG


_LANGID_RUSSIAN = 0x19  # primary language id (LANG_RUSSIAN)


def detect_system_lang() -> str:
    """Язык интерфейса Windows/ОС: ``'ru'`` для русского, иначе ``'en'``.

    Совпадает с логикой установщика (Inno Setup, ``LanguageDetectionMethod=uilanguage``:
    русский язык интерфейса -> русский, всё остальное -> английский).
    Ничего не бросает: при любой ошибке возвращает ``DEFAULT_LANG``.
    """
    import os

    # Явное переопределение (тесты, CI, отладка): FB2_STUDIO_UI_LANG=ru|en.
    forced = str(os.environ.get("FB2_STUDIO_UI_LANG") or "").strip().lower()
    if forced:
        return "en" if forced.startswith("en") else "ru"

    try:
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if windll is not None:
            lang_id = int(windll.kernel32.GetUserDefaultUILanguage())
            return "ru" if (lang_id & 0x3FF) == _LANGID_RUSSIAN else "en"
    except Exception:
        pass
    try:
        import locale

        for raw in (
            os.environ.get("LC_ALL"),
            os.environ.get("LC_MESSAGES"),
            os.environ.get("LANG"),
            (locale.getlocale()[0] if locale.getlocale() else None),
        ):
            clean = str(raw or "").strip().lower()
            if clean:
                return "ru" if clean.startswith("ru") else "en"
    except Exception:
        pass
    return DEFAULT_LANG


def plural_ru(n: int, one: str, few: str, many: str) -> str:
    abs_n = abs(int(n))
    m10, m100 = abs_n % 10, abs_n % 100
    if 11 <= m100 <= 14:
        return many
    if m10 == 1:
        return one
    if 2 <= m10 <= 4:
        return few
    return many


def plural_en(n: int, one: str, other: str) -> str:
    return one if abs(int(n)) == 1 else other


def books_count_label(n: int, lang: str = "ru") -> str:
    clean = normalize_lang(lang)
    count = int(n)
    if clean == "en":
        return f"{count} {plural_en(count, 'book', 'books')}"
    return f"{count} {plural_ru(count, 'книга', 'книги', 'книг')}"


_STRINGS: dict[str, dict[str, str]] = {
    "ru": {
        # --- ETA ---
        "eta.calculating": "расчёт…",
        "eta.finishing": "завершается…",
        "eta.under_5s": "~менее 5 сек",
        "eta.sec": "~{sec} сек",
        "eta.min_sec": "~{mins} мин {rem_s:02d} сек",
        "eta.hr_min": "~{hrs} ч {rem_m:02d} мин",
        # --- Providers ---
        "provider.local.label": "Локальный",
        "provider.local.title": "Локальный сервер",
        "provider.local.key_placeholder": "Ключ (если включён в Atomic Chat / LM Studio)",
        "provider.local.key_hint": "Для локального запуска ключ обычно не нужен (бесплатно).",
        "provider.local.description": "LM Studio, Ollama, Atomic Chat на вашем ПК",
        "provider.openrouter.label": "OpenRouter",
        "provider.openrouter.title": "OpenRouter",
        "provider.openrouter.key_placeholder": "sk-or-v1-...",
        "provider.openrouter.key_hint": "Ключ API с openrouter.ai/keys. Цены подтягиваются автоматически.",
        "provider.openrouter.description": "Единый ключ для Qwen, DeepSeek, Claude и др.",
        "provider.google.label": "Google Gemini",
        "provider.google.title": "Google Gemini API",
        "provider.google.key_placeholder": "AIza...",
        "provider.google.key_hint": "Ключ из Google AI Studio (aistudio.google.com/apikey).",
        "provider.google.description": "Прямой API Google AI Studio",
        "provider.custom.label": "Свой API",
        "provider.custom.title": "Свой OpenAI-совместимый API",
        "provider.custom.key_placeholder": "sk-...",
        "provider.custom.key_hint": "Любой OpenAI-совместимый endpoint (OpenAI, DeepSeek, Groq, Together и др.).",
        "provider.custom.description": "Любой OpenAI-совместимый сервер",
        # --- Output formats ---
        "format.fb2.hint": "родной формат приложения",
        "format.epub.hint": "для большинства читалок и приложений",
        "format.azw3.hint": "для Kindle",
        # --- Нативный EPUB → EPUB ---
        "epub.native.label": "EPUB → EPUB · вёрстка сохраняется",
        "epub.native.saved": "Сохранено в {name}",
        "epub.native.changed": "Файл изменился после открытия. Замена отменена. Сохраните книгу рядом с исходником.",
        "epub.native.work_failed": "Не удалось записать рабочую копию. Закройте файл и повторите сохранение.",
        "epub.native.unmapped": "Сохранение отменено. Исправьте или отмените правки, которые нельзя перенести в EPUB ({n}). Первая глава с такой правкой — {chapter}.",
        "epub.native.stage_headings": "Главы и оглавление остаются как в оригинале",
        "epub.native.stage_structure": "Разметка книги не меняется, правится только текст",
        "epub.native.stage_encoding": "Файл читается как есть",
        "epub.native.baseline_missing": "Исходный EPUB не найден. Выберите его заново и запустите обработку ещё раз.",
        "epub.native.verify_failed": "Не удалось безопасно собрать EPUB — прежний файл не тронут.",
        "epub.native.skipped_summary": "Не перенесено правок: {n} — они остались как в оригинале",
        "epub.native.skip.protected": "Текст внутри ссылки, сноски или кода защищён, чтобы не повредить разметку EPUB",
        "epub.native.skip.crosses_markup": "Правка пересекает границу внутренних тегов оформления",
        "epub.native.skip.merge_unsafe": "Склейка невозможна: соседний абзац содержит ссылки, теги или якоря",
        "epub.native.skip.removed": "Удалённый абзац сохранён в EPUB как в оригинале",
        "epub.native.skip.other": "Правку нельзя перенести в разметку EPUB без искажения файла",
        "epub.native.fallback": "Книгу не удалось открыть без пересборки — обрабатываю с конвертацией через FB2",
        "epub.native.meta_blocked": "книга сохранена без пересборки: название и автор попадут в файл при обычном сохранении",
        "meta.not_written": "В файл не записано: {reason}",
        "meta.processing": "Книга сейчас обрабатывается",
        "meta.relocate_failed": "Папка книги не переименована: файл занят или папка недоступна. Книга осталась на прежнем месте",
        "epub.native.convert_blocked": "Эта книга сохранена как EPUB без пересборки. Чтобы получить FB2, выберите экспорт копии в меню книги.",
        "copy.not_ready": "Завершите обработку и сохраните книгу перед экспортом.",
        "copy.missing": "Готовый файл книги не найден. Проверьте его расположение.",
        "copy.format": "Экспорт в этот формат недоступен для готового файла.",
        "copy.destination": "Укажите полный путь с нужным расширением в существующей папке вне служебного каталога.",
        "copy.exists": "Такой файл уже есть. Измените имя или выберите другую папку.",
        "copy.permission": "Нет доступа к книге или папке для сохранения.",
        "copy.invalid_fb2": "Копия не прошла проверку по схеме FB2. Файл не сохранён.",
        "copy.failed": "Не удалось создать копию. Проверьте готовый файл и место на диске.",
        "epub.native.work_missing": "Рабочая копия этой книги не найдена. Обработайте исходный EPUB заново — прежний результат останется на месте.",
        "epub.issue.too_big": "Книга слишком большая для обработки без пересборки",
        "epub.issue.projection_broken": "Структура книги в редакторе нарушена: абзац продублирован или добавлен без привязки к файлу. Верните его или отмените правку структуры",
        "epub.issue.projection_unbound": "В редакторе не осталось абзацев книги — сохранять нечего",
        "epub.issue.projection_stale": "Правки относятся к другой версии файла книги. Обработайте исходный EPUB заново",
        "epub.issue.not_zip": "Файл не похож на EPUB: архив повреждён",
        "epub.issue.drm": "Книга защищена от копирования, её нельзя обработать",
        "epub.issue.container_missing": "В книге нет META-INF/container.xml — ищу описание книги сам",
        "epub.issue.container_fallback": "Описание книги найдено без container.xml",
        "epub.issue.opf_missing": "В книге нет описания (OPF)",
        "epub.issue.opf_unreadable": "Описание книги (OPF) повреждено",
        "epub.issue.spine_empty": "В книге не найдено ни одной главы",
        "epub.issue.spine_item_missing": "Глава из списка не найдена в архиве",
        "epub.issue.unsafe_path": "Пропущен небезопасный путь внутри архива",
        "epub.issue.duplicate_member": "В архиве повторяется файл — какой из них настоящий, неясно",
        "epub.issue.mimetype_fixed": "Служебный файл mimetype приведён к стандарту",
        "epub.issue.encoding_guess": "Кодировка главы определена автоматически",
        "epub.issue.doc_unreadable": "Глава не читается и оставлена без изменений",
        "epub.issue.empty_book": "В книге нет текста, который можно править",
        # --- Native file dialog ---
        "dialog.all_books": "Все книги ({exts})",
        "dialog.fictionbook": "FictionBook (*.fb2;*.zip)",
        "dialog.all_files": "Все файлы (*.*)",
        # --- Metadata validation ---
        "meta.err.too_long": "Не длиннее {max_len} символов",
        "meta.err.title_empty": "Название не может быть пустым",
        "meta.err.check_fields": "Проверьте поля",
        "state.author_check_model": "Для проверки нужна настроенная модель: выберите её и введите ключ в «Настройках ИИ»",
        "meta.err.author_full": "Укажите имя и фамилию через пробел",
        "meta.err.series_no_range": "Номер — целое число от 1 до 9999",
        "meta.err.series_no_needs_series": "Номер указывается только вместе с серией",
        # --- Routes / API ---
        "route.not_found": "Маршрут не найден",
        "route.no_model": "Не указана модель.",
        # --- Server state common ---
        "state.conn_not_checked": "Не проверено",
        "state.chapter_general": "Общее",
        "state.unit_proofread": "абз.",
        "state.unit_ocr": "пар",
        "state.unit_headings": "кандидатов",
        "state.xml_valid": "XML валиден (XSD)",
        "state.xml_invalid": "XML читается, но структура не прошла проверку FB2",
        "state.unknown_provider": "Неизвестный провайдер: {provider_id}",
        "state.unknown_provider_short": "Неизвестный провайдер",
        "state.server_no_models": "Сервер ответил, но не вернул моделей",
        "state.server_no_models_long": "Сервер ответил, но не вернул ни одной модели",
        "state.conn_key_required": "Введите API-ключ для этого провайдера.",
        "state.conn_model_count": "Доступно моделей: {count}",
        "state.conn_error_auth": "Проверьте API-ключ и права доступа у провайдера.",
        "state.conn_error_local": "Локальный сервер не отвечает. Запустите его и проверьте адрес.",
        "state.conn_error_timeout": "Сервер ИИ не отвечает. Проверьте интернет и адрес сервера.",
        "state.conn_error_not_found": "Список моделей недоступен по этому адресу. Проверьте URL API.",
        "state.conn_error_payment": "Проверьте баланс у провайдера.",
        "state.conn_error_rate_limit": "Провайдер ограничил число запросов. Повторите проверку позже.",
        "state.conn_error_safety": "Провайдер отклонил запрос списка моделей.",
        "state.conn_error_unknown": "Не удалось получить список моделей. Проверьте адрес сервера.",
        "state.term_missing": "Термин не указан",
        "state.folder_not_found": "Папка не найдена или недоступна",
        "state.cannot_remove_running": "Эту книгу нельзя удалить, пока она обрабатывается",
        "state.cannot_clear_running": "Нельзя очистить очередь во время обработки",
        "state.item_not_in_queue": "Эта книга уже не в очереди.",
        "state.file_not_found": "Файл не найден",
        "state.cannot_edit_running": "Нельзя править книгу во время её обработки",
        "state.book_not_in_library": "Книги нет в библиотеке",
        "state.book_not_in_library_deleted": "Книги нет в библиотеке — возможно, её удалили.",
        "state.wait_processing_finish": "Дождитесь завершения текущей обработки",
        "state.unknown_format": "Неизвестный формат",
        "state.cannot_remove_lib_running": "Нельзя удалить книгу из библиотеки, пока она обрабатывается",
        "state.cannot_clear_lib_running": "Нельзя очистить библиотеку, пока идёт обработка книги",
        "state.saved_to": "Сохранено в {name}",
        "state.saved_arrow": "Сохранено → {name}",
        "state.draft_ready": "Черновик готов — нажмите «Сохранить книгу»",
        "state.finalize_not_ready": "Книга ещё не обработана — сохранять пока нечего",
        "state.finalize_pending": "Осталось спорных правок: {n}. Примите их или сохраните без них",
        "state.finalize_all_done": "Сохранено книг: {n}",
        "state.audit_ledger_title": "Проверка паспортов пачки",
        "state.merge_skipped_processing": "Пропущены книги в обработке ({n}): {titles}",
        "state.passport_updated": "Паспорт обновлён",
        "engine.draft_ready": "Черновик готов: книга проверена и ждёт сохранения",
        "state.preparing": "Подготовка…",
        "state.batch_progress": "{stage}: батч {idx}/{total}",
        "state.cannot_change_edits_running": "Нельзя менять правки во время обработки",
        "state.invalid_action": "Некорректное действие",
        "state.edit_not_found": "Правка не найдена",
        "state.structural_not_revertible": "Структурную правку нельзя откатить автоматически — используйте вкладку XML",
        "state.para_already_changed": "Текст абзаца уже изменён другой правкой — примените или откатите вручную",
        "state.group_not_found": "Группа правок не найдена",
        "state.cannot_revert_running": "Нельзя откатывать правки во время обработки книги",
        "state.cannot_save_running": "Нельзя сохранить книгу во время её обработки",
        "state.work_copy_missing": "Рабочая копия книги не найдена. Запустите обработку заново.",
        "state.work_copy_unreadable": "Не удалось прочитать рабочую копию книги",
        "state.save_failed": "Не удалось сохранить книгу",
        "state.link_blocked": "Эта ссылка не может быть открыта из приложения.",
        "state.processing_not_running": "Обработка не запущена",
        "state.processing_already_running": "Обработка уже идёт",
        "state.queue_empty_title": "Очередь пуста",
        "state.queue_empty_msg": "Добавьте хотя бы одну книгу в очередь.",
        "state.no_selected_books_msg": "Отметьте хотя бы одну книгу для обработки.",
        "state.ai_not_connected_title": "ИИ не подключён",
        "state.ai_not_connected_msg": "Подключите ИИ-сервер в Настройках или запустите только типографику (без ИИ).",
        "state.update_not_downloading": "Загрузка обновления сейчас не идёт",
        "state.update_already_running": "Обновление уже выполняется",
        "state.update_checking": "Проверяем обновления на GitHub…",
        "state.update_installing_msg": "Приложение сейчас закроется, установит новую версию и откроется снова…",
        "state.update_stopping_msg": "Аккуратно останавливаем обработку книги и сохраняем прогресс…",
        "state.update_not_ready": "Обновление ещё не скачано и не проверено",
        "state.update_wait_download": "Дождитесь завершения загрузки обновления",
        # --- Updater ---
        "updater.no_releases": "Опубликованных релизов пока нет",
        "updater.up_to_date": "Установлена актуальная версия",
        "updater.up_to_date_ver": "Установлена актуальная версия v{version}",
        "updater.new_available": "Доступна новая версия v{version}",
        # --- Pipeline stages & reasons ---
        "stage.encoding": "Символы",
        "stage.structure": "Разметка",
        "stage.ocr": "Переносы",
        "stage.headings": "Главы",
        "stage.metadata": "О книге",
        "stage.proofread": "Вычитка",
        "stage.save": "Готово",
    },
    "en": {
        # --- ETA ---
        "eta.calculating": "calculating…",
        "eta.finishing": "finishing…",
        "eta.under_5s": "~under 5s",
        "eta.sec": "~{sec}s",
        "eta.min_sec": "~{mins}m {rem_s:02d}s",
        "eta.hr_min": "~{hrs}h {rem_m:02d}m",
        # --- Providers ---
        "provider.local.label": "Local",
        "provider.local.title": "Local server",
        "provider.local.key_placeholder": "Key (if enabled in Atomic Chat / LM Studio)",
        "provider.local.key_hint": "No API key is usually needed for local servers (free).",
        "provider.local.description": "LM Studio, Ollama, Atomic Chat on your PC",
        "provider.openrouter.label": "OpenRouter",
        "provider.openrouter.title": "OpenRouter",
        "provider.openrouter.key_placeholder": "sk-or-v1-...",
        "provider.openrouter.key_hint": "API key from openrouter.ai/keys. Pricing loads automatically.",
        "provider.openrouter.description": "One key for Qwen, DeepSeek, Claude, and more.",
        "provider.google.label": "Google Gemini",
        "provider.google.title": "Google Gemini API",
        "provider.google.key_placeholder": "AIza...",
        "provider.google.key_hint": "Key from Google AI Studio (aistudio.google.com/apikey).",
        "provider.google.description": "Direct Google AI Studio API",
        "provider.custom.label": "Custom API",
        "provider.custom.title": "Custom OpenAI-compatible API",
        "provider.custom.key_placeholder": "sk-...",
        "provider.custom.key_hint": "Any OpenAI-compatible endpoint (OpenAI, DeepSeek, Groq, Together, etc.).",
        "provider.custom.description": "Any OpenAI-compatible server",
        # --- Output formats ---
        "format.fb2.hint": "native app format",
        "format.epub.hint": "for most e-readers and apps",
        "format.azw3.hint": "for Kindle",
        # --- Native EPUB → EPUB ---
        "epub.native.label": "EPUB → EPUB · layout preserved",
        "epub.native.saved": "Saved to {name}",
        "epub.native.changed": "The file changed after it was opened. Replacement cancelled. Save a separate copy next to the original.",
        "epub.native.work_failed": "Could not write the working copy. Close the file and try saving again.",
        "epub.native.unmapped": "Save cancelled. Revise or undo the edits that cannot be applied to the EPUB ({n}). First affected chapter — {chapter}.",
        "epub.native.stage_headings": "Chapters and the table of contents stay as in the original",
        "epub.native.stage_structure": "The book's markup is untouched; only the text is edited",
        "epub.native.stage_encoding": "The file is read as it is",
        "epub.native.baseline_missing": "The original EPUB was not found. Pick it again and restart processing.",
        "epub.native.verify_failed": "Could not safely build the EPUB — the previous file is untouched.",
        "epub.native.skipped_summary": "Edits not carried over: {n} — they stayed as in the original",
        "epub.native.skip.protected": "Text inside a link, footnote, or code is protected so EPUB markup stays intact",
        "epub.native.skip.crosses_markup": "Edit crosses inline formatting tag boundaries",
        "epub.native.skip.merge_unsafe": "Cannot merge: the adjacent paragraph contains links, tags, or anchors",
        "epub.native.skip.removed": "The deleted paragraph was kept in the EPUB as in the original",
        "epub.native.skip.other": "Edit cannot be safely carried over into the EPUB markup",
        "epub.native.fallback": "This book could not be opened without rebuilding — processing it with a conversion through FB2",
        "epub.native.meta_blocked": "the book was saved without rebuilding: the title and author will go into the file on a regular save",
        "meta.not_written": "Not written to the file: {reason}",
        "meta.processing": "The book is being processed right now",
        "meta.relocate_failed": "The book folder was not renamed: a file is in use or the folder is unavailable. The book stays where it was",
        "epub.native.convert_blocked": "This EPUB was saved without rebuilding. To get an FB2, export a copy from the book menu.",
        "copy.not_ready": "Finish processing and save the book before exporting.",
        "copy.missing": "The saved book file could not be found. Check its location.",
        "copy.format": "This format is unavailable for the saved file.",
        "copy.destination": "Enter a full path with the correct extension in an existing folder outside the app data directory.",
        "copy.exists": "A file with this name already exists. Change the name or choose another folder.",
        "copy.permission": "Cannot access the book or destination folder.",
        "copy.invalid_fb2": "The copy failed FB2 schema validation. No file was saved.",
        "copy.failed": "Could not create a copy. Check the saved book and available disk space.",
        "epub.native.work_missing": "The working copy of this book was not found. Process the source EPUB again — the earlier result stays in place.",
        "epub.issue.too_big": "The book is too large to process without rebuilding",
        "epub.issue.projection_broken": "The book's structure in the editor is broken: a paragraph was duplicated or added without a link to the file. Restore it or undo the structure edit",
        "epub.issue.projection_unbound": "No book paragraphs are left in the editor — there is nothing to save",
        "epub.issue.projection_stale": "These edits belong to another version of the book file. Process the source EPUB again",
        "epub.issue.not_zip": "This does not look like an EPUB: the archive is damaged",
        "epub.issue.drm": "The book is copy-protected and cannot be processed",
        "epub.issue.container_missing": "The book has no META-INF/container.xml — looking for its description myself",
        "epub.issue.container_fallback": "The book description was found without container.xml",
        "epub.issue.opf_missing": "The book has no package description (OPF)",
        "epub.issue.opf_unreadable": "The book's package description (OPF) is damaged",
        "epub.issue.spine_empty": "No chapters were found in the book",
        "epub.issue.spine_item_missing": "A listed chapter was not found in the archive",
        "epub.issue.unsafe_path": "An unsafe path inside the archive was skipped",
        "epub.issue.duplicate_member": "A file is repeated in the archive — it is unclear which one is genuine",
        "epub.issue.mimetype_fixed": "The mimetype file was brought to the standard form",
        "epub.issue.encoding_guess": "The chapter encoding was detected automatically",
        "epub.issue.doc_unreadable": "A chapter could not be read and was left unchanged",
        "epub.issue.empty_book": "The book has no text that can be edited",
        # --- Native file dialog ---
        "dialog.all_books": "All books ({exts})",
        "dialog.fictionbook": "FictionBook (*.fb2;*.zip)",
        "dialog.all_files": "All files (*.*)",
        # --- Metadata validation ---
        "meta.err.too_long": "No more than {max_len} characters",
        "meta.err.title_empty": "Title cannot be empty",
        "meta.err.check_fields": "Check the fields",
        "state.author_check_model": "Select a model in AI settings and enter an API key if required to check author names.",
        "meta.err.author_full": "Enter first and last name separated by a space",
        "meta.err.series_no_range": "Number must be an integer from 1 to 9999",
        "meta.err.series_no_needs_series": "Series number requires a series name",
        # --- Routes / API ---
        "route.not_found": "Route not found",
        "route.no_model": "Model is not specified.",
        # --- Server state common ---
        "state.conn_not_checked": "Not checked",
        "state.chapter_general": "General",
        "state.unit_proofread": "paras",
        "state.unit_ocr": "pairs",
        "state.unit_headings": "candidates",
        "state.xml_valid": "XML valid (XSD)",
        "state.xml_invalid": "XML is readable, but failed FB2 schema validation",
        "state.unknown_provider": "Unknown provider: {provider_id}",
        "state.unknown_provider_short": "Unknown provider",
        "state.server_no_models": "Server responded, but returned no models",
        "state.server_no_models_long": "Server responded, but returned no models",
        "state.conn_key_required": "Enter an API key for this provider.",
        "state.conn_model_count": "Available models: {count}",
        "state.conn_error_auth": "Check your API key and access permissions with the provider.",
        "state.conn_error_local": "The local server isn't responding. Start it and check the server URL.",
        "state.conn_error_timeout": "The AI server isn't responding. Check your internet connection and the server URL.",
        "state.conn_error_not_found": "The model list is unavailable at this address. Check the API URL.",
        "state.conn_error_payment": "Check your balance with the provider.",
        "state.conn_error_rate_limit": "The provider is rate limiting requests. Try again later.",
        "state.conn_error_safety": "The provider rejected the model list request.",
        "state.conn_error_unknown": "Could not load the model list. Check the server URL.",
        "state.term_missing": "Term is not specified",
        "state.folder_not_found": "Folder not found or unavailable",
        "state.cannot_remove_running": "Cannot remove this book while it is processing",
        "state.cannot_clear_running": "Cannot clear the queue while processing",
        "state.item_not_in_queue": "This book is no longer in the queue.",
        "state.file_not_found": "File not found",
        "state.cannot_edit_running": "Cannot edit a book while it is processing",
        "state.book_not_in_library": "Book is not in the library",
        "state.book_not_in_library_deleted": "Book is not in the library — it may have been deleted.",
        "state.wait_processing_finish": "Wait for the current processing to finish",
        "state.unknown_format": "Unknown format",
        "state.cannot_remove_lib_running": "Cannot remove a book from the library while it is processing",
        "state.cannot_clear_lib_running": "Cannot clear the library while a book is processing",
        "state.saved_to": "Saved to {name}",
        "state.saved_arrow": "Saved → {name}",
        "state.draft_ready": "Draft ready — click “Save book”",
        "state.finalize_not_ready": "The book has not been processed yet — nothing to save",
        "state.finalize_pending": "Unresolved edits left: {n}. Accept them or save without them",
        "state.finalize_all_done": "Books saved: {n}",
        "state.audit_ledger_title": "Batch passport check",
        "state.merge_skipped_processing": "Skipped books currently processing ({n}): {titles}",
        "state.passport_updated": "Passport updated",
        "engine.draft_ready": "Draft ready: the book is checked and waits to be saved",
        "state.preparing": "Preparing…",
        "state.batch_progress": "{stage}: batch {idx}/{total}",
        "state.cannot_change_edits_running": "Cannot change edits while processing",
        "state.invalid_action": "Invalid action",
        "state.edit_not_found": "Edit not found",
        "state.structural_not_revertible": "Structural edit cannot be reverted automatically — use the XML tab",
        "state.para_already_changed": "Paragraph text was already changed by another edit — apply or revert manually",
        "state.group_not_found": "Edit group not found",
        "state.cannot_revert_running": "Cannot revert edits while the book is processing",
        "state.cannot_save_running": "Cannot save the book while it is processing",
        "state.work_copy_missing": "Working copy not found. Restart processing.",
        "state.work_copy_unreadable": "Could not read the working copy of the book",
        "state.save_failed": "Could not save the book",
        "state.link_blocked": "This link cannot be opened from the app.",
        "state.processing_not_running": "Processing is not running",
        "state.processing_already_running": "Processing is already running",
        "state.queue_empty_title": "Queue is empty",
        "state.queue_empty_msg": "Add at least one book to the queue.",
        "state.no_selected_books_msg": "Select at least one book to process.",
        "state.ai_not_connected_title": "AI not connected",
        "state.ai_not_connected_msg": "Connect an AI server in Settings or run Typography only (no AI).",
        "state.update_not_downloading": "No update download is currently in progress",
        "state.update_already_running": "Update is already in progress",
        "state.update_checking": "Checking for updates on GitHub…",
        "state.update_installing_msg": "The app will now close, install the new version, and reopen…",
        "state.update_stopping_msg": "Stopping book processing and saving progress…",
        "state.update_not_ready": "Update has not been downloaded and verified yet",
        "state.update_wait_download": "Wait for the update download to finish",
        # --- Updater ---
        "updater.no_releases": "No published releases yet",
        "updater.up_to_date": "You are on the latest version",
        "updater.up_to_date_ver": "Latest version v{version} is installed",
        "updater.new_available": "New version v{version} available",
        # --- Pipeline stages & reasons ---
        "stage.encoding": "Encoding",
        "stage.structure": "Markup",
        "stage.ocr": "Line breaks",
        "stage.headings": "Chapters",
        "stage.metadata": "Metadata",
        "stage.proofread": "Proofread",
        "stage.save": "Done",
    },
}


def tr(key: str, lang: str = DEFAULT_LANG, **params: Any) -> str:
    """Translate ``key`` to ``lang`` with optional ``str.format`` parameters."""
    clean = normalize_lang(lang)
    table = _STRINGS.get(clean, _STRINGS[DEFAULT_LANG])
    text = table.get(key)
    if text is None:
        text = _STRINGS[DEFAULT_LANG].get(key, key)
    if params:
        try:
            return text.format(**params)
        except (KeyError, IndexError, ValueError):
            return text
    return text


__all__ = [
    "SUPPORTED_LANGS",
    "DEFAULT_LANG",
    "normalize_lang",
    "plural_ru",
    "plural_en",
    "books_count_label",
    "tr",
]
