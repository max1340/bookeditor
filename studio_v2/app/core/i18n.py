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
        "epub.issue.projection_broken": "Структура книги в редакторе нарушена. Отмените правку структуры или верните абзац как было",
        "epub.issue.projection_unbound": "В редакторе не осталось абзацев книги — сохранять нечего",
        "epub.issue.projection_stale": "Правки относятся к другой версии файла книги. Обработайте исходный EPUB заново",
        "epub.issue.not_zip": "Файл не похож на EPUB: архив повреждён",
        "epub.issue.drm": "Книга защищена от копирования, её нельзя обработать",
        "epub.issue.container_missing": "В книге нет container.xml — ищу описание книги",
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
        "state.batch_review_done": "Принято уверенных правок: {accepted}. Сохранено книг: {saved}",
        "state.audit_ledger_title": "Проверка паспортов пачки",
        "state.passport_updated": "Паспорт обновлён",
        "engine.draft_ready": "Черновик готов: книга проверена и ждёт сохранения",
        "state.preparing": "Подготовка…",
        "state.batch_progress": "{stage}: порция {idx}/{total}",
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
        "state.retry_ai_none": "Нет книг, у которых ИИ-вычитка прошла не полностью.",
        "state.queue_empty_title": "Очередь пуста",
        "state.update_not_downloading": "Загрузка обновления сейчас не идёт",
        "state.update_already_running": "Обновление уже выполняется",
        "state.update_checking": "Проверяем обновления на GitHub…",
        "state.update_installing_msg": "Приложение сейчас закроется, установит новую версию и откроется снова…",
        "state.update_not_ready": "Обновление ещё не скачано и не проверено",
        "state.update_wait_download": "Дождитесь завершения загрузки обновления",
        "state.update_wait_check": "Дождитесь завершения проверки обновлений",
        "state.update_dev_mode": "Автообновление недоступно при запуске из исходников — страница релиза открыта на GitHub.",
        "state.update_no_windows_asset": "В релизе не найден подходящий файл для Windows — откройте страницу на GitHub.",
        "state.update_state_changed": "Состояние обновления изменилось",
        "state.update_download_first": "Сначала скачайте и проверьте обновление",
        "state.update_save_edits_first": "Сначала сохраните правки книги — иначе они будут потеряны при перезапуске",
        "state.model_missing": "Модель не указана",
        "state.model_selected": "Выбрана модель · {model}",
        "state.xml_empty": "Пустой XML не применяется — книга не изменена",
        "state.para_index_invalid": "Некорректный индекс абзаца",
        "state.para_not_found": "Абзац не найден",
        "state.authors_need_two": "Для проверки нужно хотя бы два автора",
        "state.merge_pick_pair": "Выберите, кого с кем объединить",
        "state.merge_no_author": "«Без автора» объединять нельзя",
        "state.merge_already": "Эти авторы уже объединены",
        "state.author_changed_manually": "Автор книги уже был изменён вручную",
        "state.author_no_merges": "Для этого автора нет объединений",
        "state.author_pair_missing": "Не указана пара авторов",
        "state.usage_read_failed": "Не удалось прочитать журнал расходов",
        "state.integrity_busy_processing": "Идёт обработка книг: уборку лучше выполнить после неё",
        "state.integrity_no_selection": "Не выбрано ни одного файла",
        "state.integrity_still_running": "Проверка ещё идёт",
        "state.no_fix_to_revert": "У этой книги нет исправления, которое можно вернуть",
        "state.meta_unchanged": "Данные не изменились",
        "state.book_dir_missing": "Папка книги не найдена на диске — возможно, её переместили.",
        "state.book_file_missing": "Файл книги не найден на диске — возможно, его переместили.",
        "state.book_busy_return": "Эта книга сейчас обрабатывается — вернитесь к ходу работы",
        "state.book_files_gone": "Файлы этой книги удалены или перемещены на диске",
        "state.format_unsupported": "Формат {format} пока не поддерживается",
        "state.save_edits_first": "Сначала сохраните правки книги",
        "state.finish_processing_first": "Сначала завершите обработку книги",
        "state.output_file_missing": "Готового файла нет на диске",
        "state.work_copy_missing_open": "Рабочая копия книги не найдена. Откройте книгу из исходника и сохраните её заново.",
        "state.meta_changed_reopen": "Данные книги изменились. Откройте окно сохранения ещё раз.",
        "state.processing_not_finished": "Обработка книги не завершена",
        "state.xml_parse_cancelled": "XML книги не разобран, сохранение отменено",
        "state.meta_would_touch_text": "Правка метаданных затронула бы текст книги, сохранение отменено",
        "state.meta_fb2_invalid": "После правки метаданных книга не проходит проверку FB2, файл не изменён",
        "state.structure_check_diverges": "Проверка структуры по-разному меняет текст книги, сохранение отменено",
        "state.backup_copy_failed": "Не удалось сохранить копию для отката, файл не изменён",
        "state.book_write_failed": "Не удалось записать файл книги",
        "state.book_not_saved_yet": "Книга ещё не сохранена на диск.",
        "state.stopping_in_progress": "Обработка останавливается",
        "state.no_books_selected": "Не выбрано ни одной книги для обработки",
        "http.forbidden": "Запрещено",
        "http.not_found": "Файл не найден",
        "http.upload_too_large": "Размер загрузки превышает допустимый лимит",
        "http.bad_body": "Не удалось прочитать тело запроса",
        "http.no_files": "Файлы не получены",
        "updater.package_not_onedir": "Пакет обновления не подходит для этой версии. Скачайте полный архив релиза.",
        # --- Свободное место ---
        "space.not_enough": "Не хватает места на диске {volume}: нужно ≈ {need}, доступно {free}. Освободите место и повторите — исходные и готовые книги не тронуты.",
        "space.ran_out": "Закончилось место на диске {volume} (доступно {free}). Освободите место и повторите — исходные и готовые книги не тронуты.",
        "space.unavailable": "Диск или сетевая папка {volume} недоступны. Проверьте подключение и повторите — книги не тронуты.",
        "space.ran_out_anon": "Закончилось место на диске (доступно {free}). Освободите место и повторите — исходные и готовые книги не тронуты.",
        "space.unavailable_anon": "Диск или сетевая папка недоступны. Проверьте подключение и повторите — книги не тронуты.",
        "recovery.busy": "Идёт проверка после сбоя. Подождите несколько секунд и повторите — книги не тронуты.",
        "recovery.flush_busy": "Сейчас идёт запись книги. Дождитесь её завершения и повторите — данные не потеряны.",
        "recovery.bad_choice": "Неизвестный вариант выбора.",
        "recovery.not_conflict": "Для этой операции решение не требуется.",
        # --- Проверка целостности ---
        "integrity.index_corrupt": "Индекс библиотеки повреждён и не читается.",
        "integrity.index_malformed_entry": "В индексе библиотеки обнаружена некорректная запись без идентификатора.",
        "integrity.index_duplicate_id": "Повторяющийся идентификатор записи в индексе: {id}.",
        "integrity.output_missing": "Готовый файл книги не найден на диске.",
        "integrity.output_unavailable": "Том или сетевая папка {volume} недоступны — файл не удалён, проверьте подключение.",
        "integrity.output_permission": "Нет прав доступа к готовому файлу книги.",
        "integrity.output_unreadable": "Не удалось прочитать готовый файл книги.",
        "integrity.output_too_big": "Готовый файл превышает допустимый предел размера для проверки.",
        "integrity.output_hash_mismatch": "Контрольная сумма готового файла отличается от сохранённой в индексе (возможно, файл изменён извне).",
        "integrity.output_size_mismatch": "Размер готового файла отличается от записанного в индексе.",
        "integrity.output_corrupt_fb2": "Готовый файл FB2 не является корректным XML/FictionBook.",
        "integrity.output_corrupt_epub": "Готовый файл EPUB повреждён или не соответствует структуре архива.",
        "integrity.output_corrupt_azw3": "Готовый файл AZW3 повреждён или не читается.",
        "integrity.epub_unsafe_path": "Внутри EPUB-архива обнаружен небезопасный путь.",
        "integrity.draft_missing": "Для готового черновика не хватает рабочих данных.",
        "integrity.work_missing": "Рабочая копия книги не найдена: готовый файл на месте, но правка данных и смена формата недоступны.",
        "integrity.work_corrupt": "Рабочая FB2-копия книги повреждена.",
        "integrity.draft_corrupt": "Аварийный снимок черновика повреждён.",
        "integrity.draft_leftover": "Остался лишний аварийный снимок черновика после успешного сохранения.",
        "integrity.projection_stale": "Рабочая копия EPUB не совпадает с исходным файлом.",
        "integrity.native_baseline_missing": "Отсутствует эталонный EPUB для нативного черновика.",
        "integrity.baseline_corrupt": "Эталонный EPUB повреждён или не открывается.",
        "integrity.baseline_hash_mismatch": "Эталонный EPUB изменён после сохранения.",
        "integrity.session_corrupt": "Файл сессии правок повреждён и не читается.",
        "integrity.book_dir_missing": "Папка книги, указанная в индексе, не найдена.",
        "integrity.path_mismatch": "Готовый файл книги расположен вне папки книги, указанной в индексе.",
        "integrity.duplicate_output_link": "Несколько записей индекса указывают на один и тот же готовый файл.",
        "integrity.source_missing_paused": "Исходный файл для приостановленной книги не найден.",
        "integrity.source_unavailable_paused": "Том или папка {volume} с исходником приостановленной книги недоступны.",
        "integrity.temp_leftover": "Остался временный файл от прерванного сохранения.",
        "integrity.relocate_leftover": "Осталась временная папка от прерванного переименования книги.",
        "integrity.orphan_work": "Служебная копия книги, которой нет в библиотеке. Скорее всего, остаток от удалённой книги.",
        "integrity.orphan_session": "Сохранённые правки книги, которой нет в библиотеке.",
        "integrity.orphan_baseline": "Исходный слепок EPUB для книги, которой нет в библиотеке.",
        "integrity.orphan_library_file": "Файл книги лежит в папке библиотеки, но в списке книг его нет.",
        "integrity.corrupt_index_backup": "Найдена резервная копия повреждённого списка книг.",
        "integrity.library_dir_unavailable": "Папка библиотеки на томе {volume} сейчас недоступна.",
        "integrity.pending_intent": "Обнаружена незавершённая операция «{op}».",
        "integrity.bad_intent": "Запись о незавершённой операции повреждена и не читается.",
        # --- Updater ---
        "updater.no_releases": "Опубликованных релизов пока нет",
        "updater.up_to_date": "Установлена актуальная версия",
        "updater.up_to_date_ver": "Установлена актуальная версия v{version}",
        "updater.new_available": "Доступна новая версия v{version}",
        # --- Pipeline stages & reasons ---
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
        "epub.issue.projection_broken": "The book's structure in the editor is broken. Undo the structure edit or restore the paragraph",
        "epub.issue.projection_unbound": "No book paragraphs are left in the editor — there is nothing to save",
        "epub.issue.projection_stale": "These edits belong to another version of the book file. Process the source EPUB again",
        "epub.issue.not_zip": "This does not look like an EPUB: the archive is damaged",
        "epub.issue.drm": "The book is copy-protected and cannot be processed",
        "epub.issue.container_missing": "The book has no container.xml — looking for its description",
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
        "state.batch_review_done": "Confident edits accepted: {accepted}. Books saved: {saved}",
        "state.audit_ledger_title": "Batch passport check",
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
        "state.retry_ai_none": "No books with incomplete AI proofreading.",
        "state.queue_empty_title": "Queue is empty",
        "state.update_not_downloading": "No update download is currently in progress",
        "state.update_already_running": "Update is already in progress",
        "state.update_checking": "Checking for updates on GitHub…",
        "state.update_installing_msg": "The app will now close, install the new version, and reopen…",
        "state.update_not_ready": "Update has not been downloaded and verified yet",
        "state.update_wait_download": "Wait for the update download to finish",
        "state.update_wait_check": "Wait for the update check to finish",
        "state.update_dev_mode": "Auto-update is unavailable when running from source — the release page is open on GitHub.",
        "state.update_no_windows_asset": "No suitable Windows file in the release — open the GitHub page.",
        "state.update_state_changed": "Update state changed — try again",
        "state.update_download_first": "Download and verify the update first",
        "state.update_save_edits_first": "Save your book edits first — they would be lost on restart",
        "state.model_missing": "No model selected",
        "state.model_selected": "Model selected · {model}",
        "state.xml_empty": "Empty XML was not applied — the book is unchanged",
        "state.para_index_invalid": "Invalid paragraph index",
        "state.para_not_found": "Paragraph not found",
        "state.authors_need_two": "At least two authors are needed for the check",
        "state.merge_pick_pair": "Choose which authors to merge",
        "state.merge_no_author": "“Unknown author” cannot be merged",
        "state.merge_already": "These authors are already merged",
        "state.author_changed_manually": "The book's author was already changed manually",
        "state.author_no_merges": "No merges for this author",
        "state.author_pair_missing": "Author pair not specified",
        "state.usage_read_failed": "Could not load usage data",
        "state.integrity_busy_processing": "Books are processing — run the cleanup afterwards",
        "state.integrity_no_selection": "No files selected",
        "state.integrity_still_running": "Check is still running",
        "state.no_fix_to_revert": "This book has no fix to restore",
        "state.meta_unchanged": "No changes made",
        "state.book_dir_missing": "Book folder not found on disk — it may have been moved.",
        "state.book_file_missing": "Book file not found on disk — it may have been moved.",
        "state.book_busy_return": "This book is processing — return to the progress view",
        "state.book_files_gone": "This book's files were deleted or moved on disk",
        "state.format_unsupported": "Format {format} is not supported yet",
        "state.save_edits_first": "Save the book edits first",
        "state.finish_processing_first": "Finish processing the book first",
        "state.output_file_missing": "The finished file is not on disk",
        "state.work_copy_missing_open": "The working copy was not found. Open the book from its source and save it again.",
        "state.meta_changed_reopen": "Book info changed. Open the save dialog again.",
        "state.processing_not_finished": "Book processing is not finished",
        "state.xml_parse_cancelled": "Book XML could not be parsed — save cancelled",
        "state.meta_would_touch_text": "The metadata edit would change the book text — save cancelled",
        "state.meta_fb2_invalid": "After the metadata edit the book fails FB2 validation — file unchanged",
        "state.structure_check_diverges": "Structure validation alters the book text — save cancelled",
        "state.backup_copy_failed": "Could not save a rollback copy — file unchanged",
        "state.book_write_failed": "Could not write the book file",
        "state.book_not_saved_yet": "The book has not been saved to disk yet.",
        "state.stopping_in_progress": "Processing is stopping",
        "state.no_books_selected": "No books selected for processing",
        "http.forbidden": "Forbidden",
        "http.not_found": "File not found",
        "http.upload_too_large": "Upload exceeds the size limit",
        "http.bad_body": "Could not read the request body",
        "http.no_files": "No files received",
        "updater.package_not_onedir": "The update package does not fit this version. Download the full release archive.",
        # --- Free disk space ---
        "space.not_enough": "Not enough space on drive {volume}: about {need} needed, {free} available. Free up some space and try again — source and saved books are untouched.",
        "space.ran_out": "Drive {volume} ran out of space ({free} available). Free up some space and try again — source and saved books are untouched.",
        "space.unavailable": "Drive or network folder {volume} is unavailable. Check the connection and try again — the books are untouched.",
        "space.ran_out_anon": "The drive ran out of space ({free} available). Free up some space and try again — source and saved books are untouched.",
        "space.unavailable_anon": "A drive or network folder is unavailable. Check the connection and try again — the books are untouched.",
        "recovery.busy": "Checking after an interrupted operation. Wait a few seconds and try again — the books are untouched.",
        "recovery.flush_busy": "A book is being written right now. Wait for it to finish and try again — no data was lost.",
        "recovery.bad_choice": "Unknown choice.",
        "recovery.not_conflict": "This operation needs no decision.",
        # --- Integrity check ---
        "integrity.index_corrupt": "The library index is corrupted and unreadable.",
        "integrity.index_malformed_entry": "The library index contains a malformed entry without an ID.",
        "integrity.index_duplicate_id": "Duplicate entry ID in the library index: {id}.",
        "integrity.output_missing": "The finished book file was not found on disk.",
        "integrity.output_unavailable": "Drive or network folder {volume} is unavailable — the file is not treated as lost; check the connection.",
        "integrity.output_permission": "Permission denied when reading the finished book file.",
        "integrity.output_unreadable": "Failed to read the finished book file.",
        "integrity.output_too_big": "The finished book file exceeds the size limit allowed for verification.",
        "integrity.output_hash_mismatch": "The finished file checksum differs from the index record (it may have been modified externally).",
        "integrity.output_size_mismatch": "The finished file size differs from the size recorded in the index.",
        "integrity.output_corrupt_fb2": "The finished FB2 file is not valid XML/FictionBook.",
        "integrity.output_corrupt_epub": "The finished EPUB file is corrupted or has an invalid archive structure.",
        "integrity.output_corrupt_azw3": "The finished AZW3 file is corrupted or unreadable.",
        "integrity.epub_unsafe_path": "An unsafe path was detected inside the EPUB archive.",
        "integrity.draft_missing": "Working data is missing for this completed draft.",
        "integrity.work_missing": "The working copy is missing; the finished book is intact, but info editing and format conversion are unavailable.",
        "integrity.work_corrupt": "The working FB2 copy is corrupted.",
        "integrity.draft_corrupt": "The emergency draft snapshot is corrupted.",
        "integrity.draft_leftover": "A leftover emergency draft snapshot remains after the book was saved.",
        "integrity.projection_stale": "The EPUB working copy does not match the source file.",
        "integrity.native_baseline_missing": "The baseline EPUB for this native draft is missing.",
        "integrity.baseline_corrupt": "The baseline EPUB is corrupted or cannot be opened.",
        "integrity.baseline_hash_mismatch": "The baseline EPUB changed since it was saved.",
        "integrity.session_corrupt": "The edit session file is corrupted and unreadable.",
        "integrity.book_dir_missing": "The book directory listed in the index was not found.",
        "integrity.path_mismatch": "The finished book file is located outside the book directory listed in the index.",
        "integrity.duplicate_output_link": "Multiple index entries point to the same finished file.",
        "integrity.source_missing_paused": "The source file for this paused book was not found.",
        "integrity.source_unavailable_paused": "Drive or folder {volume} containing the paused book source is unavailable.",
        "integrity.temp_leftover": "An incomplete temporary file was found.",
        "integrity.relocate_leftover": "An incomplete book-rename folder was found.",
        "integrity.orphan_work": "A working copy of a book that is no longer in the library, likely left over from a deleted book.",
        "integrity.orphan_session": "Saved edits for a book that is no longer in the library.",
        "integrity.orphan_baseline": "An original EPUB snapshot for a book that is no longer in the library.",
        "integrity.orphan_library_file": "Book file in the library folder is not linked to any index entry.",
        "integrity.corrupt_index_backup": "A backup copy of a damaged library index was found.",
        "integrity.library_dir_unavailable": "The library folder on drive {volume} is currently unavailable.",
        "integrity.pending_intent": "An unfinished operation '{op}' was found.",
        "integrity.bad_intent": "The unfinished-operation record is corrupted or unreadable.",
        # --- Updater ---
        "updater.no_releases": "No published releases yet",
        "updater.up_to_date": "You are on the latest version",
        "updater.up_to_date_ver": "Latest version v{version} is installed",
        "updater.new_available": "New version v{version} available",
        # --- Pipeline stages & reasons ---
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
