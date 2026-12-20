# AGENTS.md — карта проекта FB2 Repair Studio

Краткая карта для агентов и разработчиков. Актуальный продукт — Studio v2
в `studio_v2/`; legacy Tkinter v1 в корне (`fb2_repair_app.py`,
`fb2_preview.py`, `ui_components.py`) поддерживается тестами и не удаляется.

## Точки входа

| Команда | Что запускает |
|---|---|
| `python studio_v2/web_ui.py` | Тонкая обёртка: `app.desktop.launcher.main()` (десктопное окно WebView2) |
| `python studio_v2/web_ui.py --browser` | Локальный сервер + UI в системном браузере |
| `python studio_v2/web_ui.py --headless-server` | Только локальный сервер, URL печатается в stdout |
| `python studio_v2/web_ui.py --self-test [report.json]` | Само проверка сборки/моста (нужна OTA и CI) |
| `python studio_v2/web_ui.py --smoke-test [report.json]` | Проверка загрузки .NET (`clr` + winforms) |

## Структура Studio v2

```text
studio_v2/
├── web_ui.py            # 20 строк: sys.path + app.desktop.launcher.main()
├── app/
│   ├── core/            # Чистый Python: БЕЗ webview/clr/tkinter/HTTP
│   │   ├── schemas.py         # EditItem, ProgressEvent, JobConfig, CostEstimate
│   │   ├── config.py          # APP_VERSION, SettingsStoreV2, пути %APPDATA%
│   │   ├── diagnostics.py     # Лог с ротацией, маскирование секретов
│   │   ├── library.py         # LibraryStore, папки библиотеки, relocate_book_dir, baselines/<id>.epub, бэкапы, patch_entry
│   │   ├── library_trash.py   # Корзина полки, проверенные копии сессии и рабочих файлов, восстановление без перезаписи
│   │   ├── library_works.py   # work_id: одна карточка на произведение, версии-файлы, кандидаты на подтверждение (server/source_choices.py — выбор исходника при импорте)
│   │   ├── author_merge.py    # Один автор под разными именами: ключи, нечёткие подсказки, AuthorAiCache, author_aliases.json (правило импорта + батч-история)
│   │   ├── diskspace.py       # Свободное место: оценка по томам, резервирование, ENOSPC/недоступный том, сообщения RU/EN (этап 16 плана 2.16)
│   │   ├── integrity.py       # Read-only проверка целостности библиотеки: индекс, хеши, форматы, сироты, недоступные тома (этап 17 плана 2.16)
│   │   ├── durable.py         # write_bytes (.part+fsync+замена), copy_verified, crash_point (только FB2RS_TEST_PROFILE+FB2RS_CRASH_POINT) (этап 18 плана 2.16)
│   │   ├── recovery.py        # Журнал намерений recovery/op-*.json, classify(intent, probe) → done|roll_forward|roll_back|defer|conflict (этап 18)
│   │   ├── usage_ledger.py    # Журнал расходов на ИИ (usage_ledger.jsonl), агрегация для «Расходов»
│   │   ├── metadata_audit.py  # Пакетный аудит паспортов («Приёмка»), детектор дублей и конфликтов форматов
│   │   ├── metadata_fix.py    # Очистка названий, проверка ответов ИИ, предложения, запись об исправлении
│   │   ├── formats/
│   │   │   ├── _staging.py    # Уникальные .part-файлы и win_long_path (\\?\... для Windows)
│   │   │   ├── base.py        # BookDocument (ABC) + ParagraphInfo + фабрика
│   │   │   ├── fb2.py         # FB2Document, legacy-движок, конвертеры, рендер
│   │   │   ├── fb2_meta.py    # Запись только title-info в готовый FB2 (XSD, бэкап, откат)
│   │   │   ├── epub_native/   # Нативный EPUB → EPUB: archive, opf, xhtml, projection,
│   │   │   │                  # reconcile, writer (write_metadata_only_epub), document (контракты — PLAN-native-epub.md)
│   │   │   ├── output.py      # Запись готовой книги (FB2/EPUB/AZW3), convert_file, write_native_book, AZW3_ENABLED
│   │   │   ├── preview.py     # Чистые XML/diff/metadata функции (без Tk)
│   │   │   ├── registry.py    # Реестр форматов результата (FB2/EPUB/AZW3), расширения, overwrite
│   │   │   ├── xsd.py         # XSD-валидация и безопасная запись FB2
│   │   │   └── export/        # Чистый экспорт из FB2: package.py, fb2_to_xhtml.py, images.py,
│   │   │                      # epub.py, azw3.py, palmdoc.py, kf8_index.py
│   │   ├── languages/
│   │   │   ├── base.py        # LanguageProfile (ABC) + фабрика/реестр
│   │   │   ├── common.py      # JSON, расстояния, термины, контекст правки
│   │   │   ├── ru.py          # RussianLanguageProfile, guard, pymorphy3
│   │   │   ├── en.py          # EnglishLanguageProfile, guard, pyspellchecker
│   │   │   └── generic.py     # Базовая типографика без ИИ-корректуры
│   │   ├── pipeline/
│   │   │   ├── engine.py      # FB2RepairEngineV2 (этапы, proofread, arbiter)
│   │   │   ├── checkpoints.py # Resume v3: SHA источника + preset sig, TTL 7 дн.
│   │   │   └── eta.py         # ETATracker, format_eta_ru
│   │   └── providers/
│   │       ├── catalog.py     # Провайдеры, модели, цены, reasoning-профили
│   │       ├── http_runtime.py # Пул httpx, AdaptiveRequestGate (слоты, backoff, пауза между запросами)
│   │       └── rate_control.py # «Умная очередь»: тариф free/paid/local, классификация 429 (минутный/суточный/кредиты),
│   │                           # RunRegulator — один AIMD-регулятор на весь запуск (все книги), план параллельности
│   ├── server/          # Локальный HTTP/SSE поверх core (без pywebview)
│   │   ├── app.py             # ThreadingHTTPServer: статика frontend/, SSE
│   │   ├── routes.py          # REST-маршруты /api/* (контракты прежнего RPC)
│   │   ├── recovery_runner.py # Исполнение вердиктов восстановления при старте, конфликты и явный выбор (/api/recovery/*)
│   │   ├── recovery_service.py # Запуск восстановления, журнал операций и ожидание завершения записей
│   │   ├── integrity_service.py # Фоновая проверка целостности, отмена и очистка
│   │   ├── library_sync.py    # Ревизии черновиков, таймеры, запись сессии и обновление полки
│   │   ├── library_removal.py # Удаление с полки, отмена отложенных записей и команды корзины
│   │   └── state.py           # StudioService (прежний WebBridge): состояние, события
│   └── desktop/         # Обвязка Windows
│       ├── launcher.py        # Zone.Identifier (ДО webview/clr), сервер+окно, --browser
│       ├── bridge.py          # Нативный мост: диалоги, Проводник, буфер обмена
│       └── updater.py         # OTA GitHub Releases (ZIP, SHA-256, откат)
├── frontend/            # Статический UI без сборщика (ES modules)
│   ├── index.html
│   ├── css/             # tokens.css, base, layout, processing, review, modals,
│   │                    # library-settings, v23 (порядок каскада сохранён)
│   ├── js/              # main.js, api.js (HTTP/SSE+fallback), state.js,
│   │                    # utils.js, progress.js, review.js, settings.js, settingshelp.js (значок «?» с подсказкой для описаний настроек), updater.js,
│   │                    # usage.js (окно «Расходы»), batchpassport.js («Паспорт пачки»),
│   │                    # metafix.js + authors.js (единое окно «Порядок в библиотеке» + реальное слияние),
│   │                    # metareview.js (окно «Данные книги»: unverified|always|off + режим правки и автодополнение авторов),
│   │                    # formats.js (переключатели и меню формата книги),
│   │                    # recovery.js (окно «Нужно решение» после сбоя: файл изменён вне приложения),
│   │                    # libraryTrash.js (корзина полки, восстановление и окончательное удаление записи)
│   └── fonts/
├── schemas/             # Локальные XSD FictionBook (офлайн)
├── backend_core.py      # Совместимый фасад поверх app.core (НЕ удалять)
├── ai_providers.py / proofread_guard.py / fb2_schema.py /
│   library_store.py / diagnostics.py / app_meta.py / updater.py
│                          # Фасады: прежние import-пути и патчи тестов
├── build_v2_exe.py      # PyInstaller (--onefile локально / --onedir релиз)
├── run_tests_v2.py      # Раннер: discovery studio_v2/tests + --self-test
└── tests/               # test_studio_v2, test_v23_features, test_release_backend,
                         # test_ota_and_batch, test_architecture, test_design_tokens,
                         # test_output_formats, test_epub_export, test_azw3_export,
                         # test_multiformat_pipeline, test_import_perf_and_events,
                         # test_review_and_undo, test_native_skipped_edits,
                         # test_epub_security_and_paths, test_resume_modes,
                         # test_native_*_safety, test_metadata_ssot, test_native_epub_meta_only,
                         # test_book_relocation, test_draft_and_finalize_lifecycle,
                         # test_metadata_batch_audit, test_author_real_merge, test_stage04_draft_recovery,
                         # test_diskspace_2_16, test_integrity_2_16, test_recovery_2_16,
                         # регрессия корректора
```

Корень репозитория: `fb2_repair_app.py` / `fb2_preview.py` — legacy фасады
(чистый движок — в `app.core.formats.fb2`, чистые функции — в
`app.core.formats.preview`; Tkinter-окна остались в корневых файлах).

## Правила слоёв

- `app/core/` не импортирует `webview`, `clr`, `tkinter`, `customtkinter`,
  `app.server`, `app.desktop`. Проверяется тестом изоляции.
- `app/server/` не зависит от pywebview: нативные ОС-операции приходят
  через `app/desktop/bridge.py` (dependency injection в StudioService).
- Будущие форматы добавляются реализацией `BookDocument`; языки —
  регистрацией `LanguageProfile` в `languages/base.py`. Для книги приоритет имеет ручной выбор
  в очереди, затем `title-info/lang` (в EPUB — язык OPF), затем эвристика по тексту.
  Профили `ru` и `en` предоставляют типографику, словарь, предфильтр, guard, схемы и промпты.
  Для остальных языков, включая uk/be, применяется `generic` без ИИ-правок слов.
  В библиотеке поля `language`, `language_profile`, `language_override` необязательны.
  Чекпоинт хранит язык и профиль. Для RU сохранён прежний ключ, для остальных профилей
  код входит в подпись. Регрессии — `test_language_profiles.py`, `test_english_profile.py`,
  `test_english_pipeline.py` и `test_book_language_ui.py`.
- Нативный EPUB → EPUB (`pipeline_mode = native_epub`, всегда для EPUB-источника с результатом EPUB):
  пайплайн видит FB2-подобную *проекцию* EPUB (каждый листовой текстовый блок → `<p n:ref="doc.ord">`),
  а при сохранении правки текста переносятся в текстовые узлы исходного XHTML побайтово
  (`epub_native.reconcile` + `writer`); остальные члены архива копируются как есть. Правки,
  которые нельзя перенести без изменения разметки (внутри ссылок/сносок, через теги), отклоняются
  и возвращаются в проекции к оригиналу. Главы и оглавление в нативном режиме не пересобираются.
  Рабочая копия `work/<id>.fb2` для таких книг — проекция (черновик пишется в `.draft.fb2`
  до замены целевого EPUB для безопасного Retry/восстановления), а не FB2 для XSD; конвертация такой
  книги в другие форматы заблокирована, а метаданные правятся в OPF через `write_metadata_only_epub`
  (серия — как `calibre:series` или коллекция EPUB3). Сессия хранит `draft_sha256` — хэш `.draft.fb2`, который она
  уже содержит: при открытии берётся сессия, если снимок не новее её (`LibraryStore.session_supersedes_draft`).
  Отложенные записи библиотеки завершает `StudioService.flush_background_writes()`. Режим и SHA-256 исходника лежат в чекпоинте (`pipeline_mode`,
  `native_sig`) и записи библиотеки (`pipeline_mode`, `native_sha256`).
- Жизненный цикл и паспорт книги (SSOT): режим сохранения один — черновик и сохранение в библиотеку. После обработки в библиотеку (`process_file(write_output=False)`)
  книга хранится как черновик (`work/<id>.fb2` + `baselines/<id>.epub` для native EPUB) и пишется в
  итоговую папку только при финализации (`finalize_item`, `finalize_all_ready`, `POST /api/library/finalize-all`).
  Единственный путь записи паспорта — `StudioService._apply_book_metadata_locked` с переносом папки
  (`relocate_book_dir`). Настройки v3: `metadata_review_on_save` (`unverified|always|off`),
  `metadata_write_to_file` (всегда `True`), `auto_audit_queue_metadata`. Плашка паспорта в шапке
  ревью открывает `POST /api/items/{id}/passport` в режиме «только правка» без финализации.
- FB2 остаётся внутренним рабочим форматом: пайплайн правит FB2-дерево, а вывод в EPUB и AZW3
  собирается из готового FB2 модулями `app/core/formats/export/` (без Calibre). Для EPUB/AZW3
  рабочая FB2-копия хранится в `%APPDATA%\FB2RepairStudio\library\work\<entry_id>.fb2`
  (для правки метаданных, открытия правок и пересборки в другой формат).
- Данные пользователя живут только в `%APPDATA%\FB2RepairStudio`
  (настройки, чекпоинты, индекс библиотеки, логи). Книги по умолчанию —
  `Документы\FB2 Repair Library`. Форматы файлов настроек/чекпоинтов/
  библиотеки не менять без миграций.

## Правила интерфейса

- Строгий, лаконичный монохром в духе Apple и текущего приложения: только токены из `css/tokens.css`,
  главная кнопка чёрная, остальные светлые или «тихие» (`btn-ghost`). Цветные кнопки запрещены.
- Не использовать «типичный AI-дизайн»: плашки-пилюли (bubbles/chips) для категорий и статусов, счётчики в
  кружках, рамки и тени вокруг каждого блока, градиенты. Метаданные — обычным текстом `--ink-2/--ink-3`;
  иерархию задают размер, насыщенность и отступы, а не контейнеры.
- Цвет только у статусов (предупреждение/ошибка) и у diff «было/стало».
- Весь видимый текст — через `t()` и строки в `locales/ru.js` и `en.js` (паритет обязателен). Не показывать
  пользователю английские значения движка там, где можно подставить локализованную подпись (например,
  вид правки по `kind`). В списках книг показывать название книги, а не имя файла.
- Анимации обязательны, но только `transform`/`opacity` и с учётом `prefers-reduced-motion`.
## Команды проверки

```powershell
python -m pytest -q --tb=short                  # весь набор (нужен pytest)
python studio_v2/run_tests_v2.py                 # 124+ unit-теста + --self-test
python studio_v2/tests/run_proofread_regression.py
python run_tests.py                              # legacy v1 + GUI smoke
python studio_v2/web_ui.py --headless-server     # ручная проверка: http://127.0.0.1:PORT
python studio_v2/build_v2_exe.py --name FB2RepairStudio_v2.3.6 --onedir
```

## Сборка и релиз

- Источник версии: `APP_VERSION` в `app/core/config.py` (фасад `app_meta.py`).
- `build_v2_exe.py` кладёт `frontend/` как `frontend`, `schemas/` как
  `schemas`, пишет `<exe>.exe.config` (`loadFromRemoteSources`) и собирает
  пакеты `app.*`.
- Установщик: `installer/setup.iss` (Inno Setup 6, per-user, `PrivilegesRequired=lowest`,
  постоянный `AppId`, выбор папки, очистка `{app}\_internal`). Сборка:
  `ISCC.exe /DAppVersion=X.Y.Z installer/setup.iss` → `release-assets\FB2-Repair-Studio-Setup-vX.Y.Z-win64.exe`.
- Оформление мастера установки: `installer/shell.iss` (подключается из `setup.iss`; палитра из
  `tokens.css`, свои плоские кнопки поверх штатных, тонкая линия прогресса, страницы
  приветствия/папки/завершения; код выполняется только в интерактивном режиме, тихая
  установка и OTA его не затрагивают). Картинки панели — `installer/assets/*.bmp`
  (генерирует `installer/make_assets.py`, нужен Pillow). Блок «Что нового» на странице
  завершения берётся из `CHANGELOG.md`: `python installer/make_whatsnew.py [--version X.Y.Z]`
  пишет `installer/whatsnew.iss` (хранится в репозитории, `release.yml` пересоздаёт под тег;
  тест `test_installer_shell.py` ловит устаревший файл).
- Релиз: тег `vX.Y.Z`, совпадающий с `APP_VERSION` → `.github/workflows/release.yml`
  (тесты → onedir → CLR smoke с Mark of the Web → self-test → Setup.exe + ZIP +
  единый `sha256sums.txt` → GitHub Release).
- **ОБЯЗАТЕЛЬНОЕ ПРАВИЛО ВЫПУСКА РЕЛИЗА:** для любого коммита-релиза и пуша **всегда** используй `RELEASE_NOTES.md` + `python scripts/release.py` (НЕ правь вручную `APP_VERSION`, `CHANGELOG.md`, `installer/whatsnew.iss`, НЕ делай `git add -A` и не создавай теги вручную). Запиши пользовательские заметки в `RELEASE_NOTES.md`, затем запусти `python scripts/release.py --bump patch -m "..."` (или `--bump minor` / точную версию `X.Y.Z`, и `--add <новые файлы>` при наличии новых untracked-файлов). Скрипт сам обновит `APP_VERSION`, `CHANGELOG.md`, `installer/whatsnew.iss`, прогонит тесты, сделает коммит, тег и push, и очистит `RELEASE_NOTES.md`.
- Не освобождать пины `pywebview==6.2.1`, `pythonnet==3.2.1`, `clr_loader==0.3.1`
  без smoke-прогона. Очистка Zone.Identifier в `launcher.py` обязана
  выполняться до любых импортов webview/clr.
