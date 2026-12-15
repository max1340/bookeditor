# HANDOFF — передача проекта FB2 Repair Studio

Актуальное состояние на **v2.5.4** (тег `v2.5.4`).
Этот файл — главная точка входа для продолжения работы на другом устройстве.
Исторические журналы ранних этапов: `plan.md`, `implemented_features.md`, `ISSUES_LOG.md`
(они описывают разработку v1/V2 до релизной нумерации 2.3.x; при расхождениях верить этому файлу и `README.md`).

- Репозиторий: https://github.com/max1340/bookeditor
- Ветка разработки: `main`
- Актуальная версия приложения: `APP_VERSION = "2.5.4"` в `studio_v2/app/core/config.py` (единственный источник версии; `studio_v2/app_meta.py` — совместимый фасад)

---

## 1. Что это за программа

Windows-десктоп для восстановления и корректуры электронных книг
(FB2, EPUB, DOCX, TXT, HTML, RTF → валидный FB2) на **Python + pywebview (WebView2)**.
Интерфейс — локальные HTML/CSS/JS в `studio_v2/frontend/` (ES-модули без сборщика), обмен с бэкендом — локальный HTTP/SSE сервер (`studio_v2/app/server/`); `studio_v2/web_ui.py` — тонкая точка входа в `app.desktop.launcher.main()`, нативные ОС-действия — `app/desktop/bridge.py`. Карта новой архитектуры — в корневом `AGENTS.md`.

## 2. Что уже сделано (по релизам)

### База (v1 → v2)
- Движок обработки FB2: определение кодировок (UTF-8 BOM/без, Windows-1251, KOI8-R, CP1252), чтение `.fb2.zip` в памяти, фикс вложенных `<p>`, битых сносок/ссылок, нормализация секций, типографика (тире диалогов, кавычки-«ёлочки», пробелы), конвертация EPUB/DOCX/TXT/HTML/RTF в FB2 с сохранением обложек и `<binary>`.
- Старый Tkinter-интерфейс v1 жив в корне (`fb2_repair_app.py`, `ui_components.py`, `fb2_preview.py`) и поддерживается тестами `run_tests.py`; актуальный продукт — Studio v2 в `studio_v2/`.
- Studio v2: тёмный/светлый монохромный UI, очередь книг, живое превью «Было → Стало», вкладки «Книга», «До/После», «XML», живой лог, ETA/телеметрия, пресеты обработки, библиотека книг, статистика по каждой книге.

### ИИ-корректура
- Провайдеры: локальные LM Studio / Atomic Chat / Ollama / llama.cpp / vLLM и облачные OpenRouter / Google Gemini / OpenAI / любые OpenAI-совместимые. Быстрый выбор модели, смета стоимости до запуска (`Оценка: ~$… · ~N порций`).
- Режимы вычитки «Умная» (предфильтр + только подозрительные абзацы) и «Полная» (+ вторая перепроверка спорных правок батчем).
- Guard-фильтр `studio_v2/proofread_guard.py` на `pymorphy3`: блокирует смену падежей и форм слов, правки имён собственных книги (автословарь + пользовательский словарь), переписывание стиля; уровни «уверенные» (автоматом) и «спорные» (ручное решение). Регрессия: 54 абзаца, 0 ошибочных автоправок на ловушках.
- `fast_no_think`: адаптивное отключение рассуждений моделей (OpenRouter `reasoning`, локальные `chat_template_kwargs`, `reasoning_effort` у OpenAI/Google) с фолбэком при HTTP 400.
- Понятные ошибки API пользователю (401/403, 402, 404, 429, таймаут), технические детали — только в журнал; секреты в логах маскируются (`studio_v2/diagnostics.py`).

### v2.3.0 (коммит `bcf9351`)
- **Обязательная XSD-валидность результата**: локальные официальные схемы FictionBook в `studio_v2/schemas/` (офлайн), детерминированный автофикс, запись только валидного файла; при непрохождении — `_invalid.fb2` + `.xsd-errors.txt`, исходник не перезаписывается (`studio_v2/fb2_schema.py`).
- **Resume/чекпоинты v3**: ключ = SHA-256 книги + отпечаток пресета; прогресс после каждой порции в `%APPDATA%\FB2RepairStudio\checkpoints`; в карточке книги «Найден сохранённый прогресс (X из Y порций)» с кнопками «Продолжить»/«Начать заново»; устаревшие (>7 дней) чистятся при запуске.
- Защита сложных блоков (стихи, таблицы, `binary`, `subtitle`, `code`, эпиграфы, цитаты, сноски) от OCR-склейки и агрессивной обработки.
- Транспортные ретраи API: timeout/connection и HTTP 429/500/502/503, паузы 2с → 5с → 15с, `Retry-After`, прерывание остановкой.
- Публичная сборка переведена на PyInstaller `--onedir`; добавлен GitHub Actions релиз (тесты → сборка → ZIP → `sha256sums.txt` → GitHub Release).

### v2.3.1 (коммит `20dcb63`)
- **Полноценное OTA-обновление в одно нажатие** «Скачать и обновить»: загрузка в `.part` → обязательные проверка размера и SHA-256 → проверка целостности/безопасности ZIP → внешний PowerShell-установщик ждёт закрытия приложения (PID, до 120 сек), заменяет всю папку (включая `_internal`), прогоняет `--self-test` новой сборки, запускает её; при ошибке — откат к предыдущей версии. Поддерживаются переходы onedir→onedir, onefile→onedir и onefile→onefile. Установка блокируется при идущей обработке или несохранённых правках; есть отмена загрузки и фазы в UI.

### v2.3.2 (коммит `d52c8b2`)
- **Фикс падения релиза после скачивания ZIP из браузера** (`Failed to resolve Python.Runtime.Loader.Initialize` из-за Mark of the Web на DLL):
  - приложение при старте (до импорта `webview`/`clr`) снимает `Zone.Identifier` с DLL в `_internal/pythonnet|clr_loader|webview`;
  - сборка кладёт рядом с EXE `<имя>.exe.config` с `loadFromRemoteSources enabled="true"`;
  - версии закреплены: `pywebview==6.2.1`, `pythonnet==3.2.1`, `clr_loader==0.3.1` (Python 3.14.x совместим);
  - в CI перед публикацией: проверка наличия `Python.Runtime.dll` и `.exe.config`, искусственная установка Mark of the Web и запуск `--smoke-test` (`import clr` + `webview.platforms.winforms`) собранного EXE.

### v2.3.3 (тег `v2.3.3`) — установщик Inno Setup и тихое OTA
- **Дистрибуция переведена на установщик Inno Setup** поверх сборки PyInstaller `--onedir`; портативный `.zip` сохранён как дополнительный артефакт.
- `installer/setup.iss`: постоянный `AppId {{322E8A4C-48BC-4959-A112-C6F508C8BFB0}`, версия через `/DAppVersion=…`, `PrivilegesRequired=lowest` → `{localappdata}\Programs\FB2 Repair Studio` (без UAC при установке и OTA), `ArchitecturesAllowed=x64compatible`, `Compression=lzma2/max` + `SolidCompression=yes`, языки ru/en, ярлык в «Пуск» + опциональный на рабочем столе.
- **Чистое обновление**: `[InstallDelete]` удаляет `{app}\_internal` до копирования новой версии (после рефакторингов не остаётся устаревших DLL/модулей), `CloseApplications=yes` + `CloseApplicationsFilter=*.exe,*.dll`, в `[Files]` попадает и `<exe>.exe.config`.
- **Надёжный перезапуск**: `[Code]` ждёт `/WAITPID=<pid>` до 10 секунд (OpenProcess/WaitForSingleObject); `[Run]` — обычный чекбокс «Запустить» (`postinstall skipifsilent`) и отдельная запись с `Check: ShouldAutoStart` для `/AUTOSTART=1`.
- **`app/desktop/updater.py`**: режим определяется по наличию `unins000.exe` рядом с `sys.executable` (`installed`) иначе `portable`; ассеты выбираются строго по режиму — `FB2-Repair-Studio-Setup-v*-win64.exe` или `FB2-Repair-Studio-v*-win64.zip` (регулярные выражения, старые имена ZIP — только как совместимость для portable).
- **Проверка целостности**: загрузка в `%TEMP%\fb2_repair_update\<download-*>` с прогрессом в UI, обязательная сверка SHA-256 по `sha256sums.txt` из того же релиза до запуска установки; при несовпадении файл удаляется и показывается понятная ошибка. Без манифеста обновление не устанавливается (digest GitHub — только fallback для старых релизов).
- **Тихое OTA установленной версии**: `subprocess.Popen` с `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`, аргументы `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /CLOSEAPPLICATIONS /AUTOSTART=1 /WAITPID=<os.getpid()>`.
- **Корректное завершение**: `StudioService` получил `attach_update_shutdown()`; перед выходом останавливаются HTTP-сервер и SSE, закрывается окно WebView2, сбрасываются настройки и логи, процесс выходит с кодом 0. При обычном старте старые временные файлы OTA чистятся.
- **UI**: если подходящего ассета нет, кнопка предлагает открыть страницу релиза; светлая монохромная палитра не менялась.
- **CI**: проверка `v{APP_VERSION} == тег` до сборки (защита от цикла обновлений), поиск `ISCC.exe` в PATH и стандартных путях, сборка Setup.exe, единый `sha256sums.txt` для обоих файлов, публикация трёх артефактов.
- **Тесты**: определение режима, выбор ассета для обоих режимов, разбор `sha256sums.txt` и валидный/битый хеш, команда Inno Setup с `/VERYSILENT`, `/AUTOSTART=1`, `/WAITPID`, сравнение версий; плюс статический контракт `installer/setup.iss` и обновлённый контракт workflow. Полный набор — `pytest -q`: **153 passed**.
- Локальная сборка Inno Setup 6.7.3, тихая установка/переустановка (с проверкой удаления `_internal`)/self-test/удаление — успешно.

### v2.3.9 (тег `v2.3.9`)
- **UX-полировка главного экрана**: убран тумблер ИИ из шапки (режим задаётся сценарием), удалён дублирующий выбор режима из dropzone, верхние «Файлы…»/«Папка…» скрываются при пустой очереди, запуск при пустой очереди неактивен, а во время обработки блокируются сценарии и переключатель «Вычитка: Умная | Полная».
- **Светлая системная рамка Windows 11**: новый `app/desktop/win_style.py` применяет DWM-атрибуты 20/19 и caption color 35 с безопасным фолбэком; вызов подключён к событию показа окна.
- **Исправлены даты библиотеки**: `library.py` нормализует секунды/миллисекунды/ISO к Unix ms и мигрирует старые записи; `formatLibDate()` на фронтенде понимает все три формата, поэтому 21.01.1970 больше не появляется.
- **Исправлены заголовки глав**: общий `extract_title_text()` соединяет абзацы `<title>` через « — », нормализует переносы и не склеивает inline-теги.
- **Видимый пробельный diff**: `render_inline_word_diff()` показывает «·», «⍽», «⇥» и «↵» для изменённых пробелов; лайв-превью использует готовый HTML и не схлопывает пробелы.
- **Полировка**: кнопки карточек библиотеки выровнены, нулевая стоимость показывается как «Бесплатно», скорость токенов округляется, подпись «отсечено защитой», блок «Обновления» в настройках объединён.
- **Тесты**: новый `studio_v2/tests/test_ux_polish.py` + `ux_polish_cases.mjs`; полный `pytest -q` — **175 passed**, `run_tests_v2.py` — **159 tests OK** + self-test.
- Релиз опубликован (2026-12-14, тег `v2.3.9`), workflow run `49346023675` — success; 3 ассета: Setup.exe, ZIP, `sha256sums.txt`. Страница релиза: https://github.com/max1340/bookeditor/releases/tag/v2.3.9

### v2.3.8 (тег `v2.3.8`)
- **Багфикс `<subtitle>` вне `<p>`**: `subtitle` добавлен в `KEEP_TAGS` (`studio_v2/app/core/formats/fb2.py`), поэтому детерминированный структурный проход больше не оборачивает разделители сцен `<subtitle>* * *</subtitle>` в `<p>`. Сохранение даёт валидный `…_fixed.fb2` вместо черновика `…_fixed_invalid4.fb2` с 40 ошибками XSD FictionBook.
- **Регрессионный тест** `SchemaTests.test_subtitle_stays_direct_child_of_section` (`studio_v2/tests/test_release_backend.py`) фиксирует, что `<subtitle>` остаётся прямым потомком `<section>`.
- Релиз опубликован (2026-12-14, тег `v2.3.8`), workflow run `49334821522` — success; 3 ассета: Setup.exe, ZIP, `sha256sums.txt`. Страница релиза: https://github.com/max1340/bookeditor/releases/tag/v2.3.8

### v2.3.7 (тег `v2.3.7`)
- **Окно обновления переделано** (`studio_v2/frontend/index.html`, `css/library-settings.css`, `js/updater.js`): `modal-head` / прокручиваемый `modal-body` / закреплённый `modal-foot`; версия в чипе `vX → vY`; «Что нового» отдельной карточкой; подсказка о сохранности данных; статус и прогресс всегда над changelog.
- **Безопасный разбор changelog** — новый `studio_v2/frontend/js/release_notes.js`: заголовки, абзацы, списки, `strong/em/code`, ссылки; собирается только через `createElement`/`textContent`, без `innerHTML`. Служебные разделы («Файлы», «SHA-256», «Установка», «Full Changelog»), таблицы, длинные хеши и HTML вырезаются; пробелы вокруг inline-фрагментов сохраняются. Длинный текст сворачивается до 168px с кнопкой «Показать все изменения».
- **Этапы и состояния**: «Загрузка» (проценты + МБ) → «Проверка SHA-256» → «Тихая установка и перезапуск»; во время активной фазы закрытие и «Позже» заблокированы, загрузку отменяет отдельная кнопка; ошибка показывает причину, кнопка повторяет действие, busy-состояние не залипает; при запуске обновления UI сразу переходит в `downloading/installing`.
- **Тесты**: `studio_v2/tests/release_notes_cases.mjs` + `test_release_notes.py` (Node, контракт разбора, XSS/таблицы/хеши/пробелы; скипается без Node), расширенный UI-контракт в `test_ota_and_batch.py` (структура окна, запрет `innerHTML` в `updater.js` и `release_notes.js`). Полный набор — **154 passed**.
- Релизное описание 2.3.7 и последующих версий делается коротким: несколько пунктов «Что нового» без таблиц/хешей; полный список артефактов — в `sha256sums.txt` и на странице релиза.
- Релиз опубликован (2026-12-14, тег `v2.3.7`, коммит `fafd307`), CI зелёный (2m46s); артефакты: Setup.exe `3bc5400e…`, ZIP `ad6512de…`, единый `sha256sums.txt`.
- **Живой OTA-переход `2.3.6 → 2.3.7` подтверждён на реальной установке**: установленная 2.3.6 увидела `latest 2.3.7`, `update_available True`, Setup.exe и `sha256_expected`, совпавший с `sha256sums.txt`; загрузка 37 599 944 Б шла с прогрессом, завершилась сверкой SHA-256, приложение закрылось на ~32-й секунде, тихий Setup установил 2.3.7 в ту же папку и запустил GUI. После обновления: `DisplayVersion 2.3.7`, в папке только `FB2RepairStudio_v2.3.7.exe`, повторная проверка — «установлена последняя версия».
- **Данные пользователя**: `library.json` (1 запись, выходной FB2 на месте), книга в `Documents\FB2 Repair Library` (16 fb2, 2.26 МБ), настройки и ключи провайдеров, `models_cache`, `custom_dictionary`, каталог библиотеки — сохранены. `settings.json` перезаписывается перед OTA штатным `_flush_settings_for_update()` (санитайз в порядок ключей), размер до/после совпал — 125 503 Б; значения (openrouter, модель, timeout, batch_size, concurrency, library_dir) не изменились.
- **Проверка нового окна в установленной 2.3.7**: `_internal/frontend` содержит `release_notes.js` и новую разметку; headless-запуск установленного exe показывает `current_version 2.3.7`, а фикстура «2.3.7 → 2.3.8» рендерит чистое окно без Markdown-артефактов, с этапами и сворачиваемым changelog.

### v2.3.6 (тег `v2.3.6`)
- **Установщик удаляет exe прошлых версий**: после `ssPostInstall` перебираются `{app}\FB2RepairStudio_v*.exe`, кроме текущего `{#AppExeName}`, и удаляются вместе с `.config`; занятые файлы пропускаются (`DeleteFile` без ошибок/перезагрузки). Раньше в папке накапливались 2.3.3, 2.3.4, 2.3.5.
- `AppSourceDir` в `installer/setup.iss` можно переопределить через `/DAppSourceDir=…` — только для локальной проверки компиляции ISCC на заглушке (боевая сборка по-прежнему `{version}`).
- Проверочная версия для живого OTA-перехода `2.3.5 → 2.3.6` из установленного приложения (кнопка «Обновить до v2.3.6» в настройках).
- Релиз опубликован (2026-12-14, коммит `c5f817e`, тег `v2.3.6`); API-проверка установленной 2.3.5: `latest 2.3.6`, `update_available True`, ассет Setup.exe, ожидаемый SHA-256 из `sha256sums.txt` совпадает с ассетом релиза.

### v2.3.5 (тег `v2.3.5`)
- **Обновление доступно прямо из настроек**: при найденной версии рядом с «Проверить обновления» появляется кнопка «Обновить до vX.Y.Z»; после ручной проверки окно обновления (`modal-update`) открывается автоматически. Раньше вход был только через малозаметный badge в верхней панели, и в 2.3.4 пользователь не мог обновиться из интерфейса.
- Общий `openUpdateModal()` для badge и настроек; ошибки проверки/запуска показывают сообщение в настройках/окне и не оставляют вечное busy-состояние.
- Живой OTA-переход `2.3.4 → 2.3.5` подтверждён на реальной установке (2026-12-14): ручная проверка в интерфейсе → окно обновления → «Скачать и обновить» → загрузка и проверка SHA-256 → тихое обновление в ту же папку без UAC → автоматический запуск 2.3.5. Настройки в `%APPDATA%` не изменились (хеш settings.json совпал), маркерный файл в `_internal` удалён, запись в реестре одна (`DisplayVersion 2.3.5`), повторная проверка не предлагает обновление.

### v2.3.4 (тег `v2.3.4`)
- **Явный выбор папки установки**: `DisableDirPage=no` — мастер всегда показывает страницу «Папка установки» с кнопкой «Обзор...»; в собранном CI-ассете v2.3.3 эта правка ещё не была включена.
- Тестовая версия для проверки живого OTA-перехода `2.3.3 → 2.3.4` на реальной установке.

### Опубликованные релизы
| Версия | Setup.exe | SHA-256 Setup | ZIP | SHA-256 ZIP |
|---|---|---|---|---|
| v2.3.0 | — | — | `FB2-Repair-Studio-v2.3.0-win64.zip` | `62af5639920c5b696b7b0ec306aacf6c4627023a06fb83c24dcb69194c045041` |
| v2.3.1 | — | — | `FB2-Repair-Studio-v2.3.1-win64.zip` | `13699c5634f05628eb396aaaba2b9f4728913d807ef64edfb61b8a911175b92d` |
| v2.3.2 | — | — | `FB2-Repair-Studio-v2.3.2-win64.zip` | `404444ff908c27dd8ddb5c6aa2c0cf6ca52781eef6c0628e4d57a6f72c44a12e` |
| v2.3.3 | `FB2-Repair-Studio-Setup-v2.3.3-win64.exe` | `08999cf820c924e705a7b05198b5c1227c25ce42705db9e885cea33e619d150c` | `FB2-Repair-Studio-v2.3.3-win64.zip` | `1bbad364f8613dea29184850a71c8e71f136637691605421677b85587bed11da` |
| v2.3.4 | `FB2-Repair-Studio-Setup-v2.3.4-win64.exe` | `32d7233110214b7d73a38ea96dd190e338caba5b8165aeabc8238d7b253d5db7` | `FB2-Repair-Studio-v2.3.4-win64.zip` | `965687cf9bd1db7b4e57c9a98b7581c09c93962abf641b099e996e040311f622` |
| v2.3.5 | `FB2-Repair-Studio-Setup-v2.3.5-win64.exe` | `2265d66947470dbfc4e22d953e4175e7913926b6880da395ef05dff4abf1f02d` | `FB2-Repair-Studio-v2.3.5-win64.zip` | `02e782fb68c62ff1e85a1b7b8396fa3a4bbe0e3498195d00e3a2a270327d1ed2` |
| v2.3.6 | `FB2-Repair-Studio-Setup-v2.3.6-win64.exe` | `4635f109fd839504b3f5607db293eaf1c3173fdca037f38d6647a154bfe966f5` | `FB2-Repair-Studio-v2.3.6-win64.zip` | `eed7a79726f9fa8db3f9626865729091f7d75a32e6970efd585eafb0b0b54e01` |
| v2.3.7 | `FB2-Repair-Studio-Setup-v2.3.7-win64.exe` | `3bc5400e3d3f7d592a9eb2b82e0b0781284f200eeeb92024ca44120113602900` | `FB2-Repair-Studio-v2.3.7-win64.zip` | `ad6512de30f4ee565134c9fcd6cfaf5b25c0dd559ee3d6a694f4886a0f9f8ecd` |
| v2.3.8 | `FB2-Repair-Studio-Setup-v2.3.8-win64.exe` | `1404ba3070a7f43f1c5f513deff393a0e5308e8535d6819e8d877af9eb61ca22` | `FB2-Repair-Studio-v2.3.8-win64.zip` | `f7f0d1fdaa49675ee3d5ccd0361d43d97a1099a6429d0a63e8d434c74e102bcf` |
| v2.3.9 | `FB2-Repair-Studio-Setup-v2.3.9-win64.exe` | `4adaf6eb033f742aac25926838cb4129304dc312604053ef706fcb333ae6e5d5` | `FB2-Repair-Studio-v2.3.9-win64.zip` | `7d2723a234e72eba0ddf59c239656a9f617c24b9c2ba4d16b352e868d3b6f9b9` |

Все релизы: https://github.com/max1340/bookeditor/releases

## 3. Карта репозитория

| Путь | Что это |
|---|---|
| `studio_v2/web_ui.py` | Тонкая точка входа (20 строк): `app.desktop.launcher.main()`; совместимые алиасы через `__getattr__` |
| `studio_v2/backend_core.py` | Совместимый фасад поверх `app.core` (движок — `app/core/pipeline/engine.py`, настройки — `app/core/config.py`, чекпоинты — `app/core/pipeline/checkpoints.py`) |
| `studio_v2/app/core/` | Чистое ядро: форматы (FB2/XSD/preview), языки (RU/guard), пайплайн, провайдеры, библиотека, диагностика — без GUI/HTTP |
| `studio_v2/app/server/` | Локальный HTTP + SSE сервер: `app.py` (статика/SSE), `routes.py` (`/api/*`), `state.py` (`StudioService`, прежний `WebBridge`) |
| `studio_v2/app/desktop/` | `launcher.py` (Zone.Identifier, окно WebView2, `--browser`/`--headless-server`), `bridge.py` (нативные диалоги/Проводник/буфер), `updater.py` (OTA) |
| `studio_v2/ai_providers.py` | Провайдеры ИИ, каталоги моделей, цены, смета |
| `studio_v2/proofread_guard.py` | Морфологический guard-фильтр корректуры (`pymorphy3`) |
| `studio_v2/fb2_schema.py` | XSD-валидация и автофикс FB2, безопасная запись |
| `studio_v2/schemas/` | Локальные XSD FictionBook 2.0 + лицензия |
| `studio_v2/library_store.py` | Библиотека готовых книг (раскладка по авторам, бэкапы исходников) |
| `studio_v2/diagnostics.py` | Журнал с ротацией, маскирование секретов, диагностика ошибок |
| `studio_v2/updater.py` | Фасад OTA поверх `app/desktop/updater.py` (тот же module-объект): проверка релиза, выбор Setup.exe/ZIP по режиму установки, скачивание с SHA-256, тихий Inno Setup для installed и PowerShell-установщик с откатом для portable |
| `installer/setup.iss` | Установщик Inno Setup 6: per-user без UAC, постоянный `AppId`, выбор папки, очистка `_internal`, `/WAITPID` + `/AUTOSTART`, языки ru/en |
| `studio_v2/app_meta.py` | Фасад: `APP_VERSION`, `GITHUB_REPO` из `app/core/config.py` — единственный источник версии |
| `studio_v2/frontend/` | Интерфейс: `index.html`, `css/*.css`, `js/*.js` (ES-модули), шрифты |
| `studio_v2/build_v2_exe.py` | Сборка PyInstaller (`--onefile` локально / `--onedir` для релиза), пишет `.exe.config` |
| `studio_v2/run_tests_v2.py` | Полный тестовый раннер Studio v2 (юнит-тесты + self-test WebBridge) |
| `studio_v2/tests/` | `test_studio_v2.py`, `test_v23_features.py`, `test_release_backend.py`, `test_ota_and_batch.py`, регрессия корректора |
| `fb2_repair_app.py`, `fb2_preview.py`, `ui_components.py` | Движок и UI старой v1 (Tkinter) — не удалять, на нём часть тестов |
| `run_tests.py`, `tests/` | Тесты v1 |
| `.github/workflows/release.yml` | CI-релиз: проверка тега/версии → тесты → совместимость .NET → onedir-сборка → smoke/self-test → Setup.exe (ISCC) + ZIP + единый `sha256sums.txt` → Release |
| `requirements.txt` | Зависимости (версии pywebview/pythonnet/clr_loader закреплены — см. §6) |
| `plan.md`, `implemented_features.md`, `ISSUES_LOG.md` | Исторические журналы разработки v1/v2 |

Корневой `FB2RepairStudio.spec` — легаси старой сборки v1, релизом v2 не используется.

## 4. Продолжение на другом устройстве

```powershell
git clone https://github.com/max1340/bookeditor.git
cd bookeditor
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# для локальных сборок дополнительно:
pip install "PyInstaller==6.22.3"
python studio_v2\web_ui.py
```

Требования: Windows 10/11, Python 3.11–3.15 (рекомендуется 3.14.x — на нём собирается релиз), WebView2 Runtime (есть в Windows 11; для Windows 10 — установить отдельно).

### Данные пользователя НЕ лежат в репозитории
Настройки, ключи API, библиотека, чекпоинты и журналы хранятся в `%APPDATA%\FB2RepairStudio\`
(`settings.json`, `checkpoints\`, `library\`, `logs\fb2_repair_studio.log`).
Книги библиотеки по умолчанию — в `Документы\FB2 Repair Library`.
Чтобы перенести рабочее окружение: скопируй папку `%APPDATA%\FB2RepairStudio` на новое устройство
безопасным способом и/или просто введи ключи заново. **Никогда не коммить `settings.json`** (он в `.gitignore`)
и не публикуй API-ключи; если ключ когда-либо попадал в открытый доступ — перевыпусти его у провайдера.

## 5. Проверка и сборка

```powershell
# Полный набор Studio v2: 159 тестов + self-test WebBridge
.\.venv\Scripts\python.exe studio_v2\run_tests_v2.py

# Регрессия корректора (54 абзаца)
.\.venv\Scripts\python.exe studio_v2\tests\run_proofread_regression.py

# Тесты старой v1
.\.venv\Scripts\python.exe run_tests.py

# Локальные сборки
.\.venv\Scripts\python.exe studio_v2\build_v2_exe.py --name FB2RepairStudio_v2.3.9            # onefile рядом
.\.venv\Scripts\python.exe studio_v2\build_v2_exe.py --name FB2RepairStudio_v2.3.9 --onedir   # папка для релиза

# Проверки собранного EXE
studio_v2\FB2RepairStudio_v2.3.9\FB2RepairStudio_v2.3.9.exe --smoke-test report.json
studio_v2\FB2RepairStudio_v2.3.9\FB2RepairStudio_v2.3.9.exe --self-test report.json

# Установщик (нужен Inno Setup 6; ISCC.exe обычно в %LOCALAPPDATA%\Programs\Inno Setup 6)
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" "/DAppVersion=2.3.9" installer\setup.iss
# → release-assets\FB2-Repair-Studio-Setup-v2.3.9-win64.exe
```

## 6. Как выпустить новый релиз

1. Подними версию в `studio_v2/app/core/config.py` (`APP_VERSION`), при необходимости — дефолт в `installer/setup.iss`, и добавь раздел «Что нового» в `README.md`.
2. Прогони `pytest -q` и `studio_v2\run_tests_v2.py` — всё зелёное.
3. Закоммить в `main` и запушь.
4. Создай аннотированный тег и запушь его — это триггер релиза:

```powershell
git tag -a v2.3.9 -m "FB2 Repair Studio v2.3.9"
git push origin v2.3.9
```

Workflow сам сверит тег с `APP_VERSION`, проверит тесты и совместимость Python/pythonnet,
соберёт `--onedir`, прогонит CLR smoke-test с имитацией Mark of the Web и полный self-test,
соберёт установщик через `ISCC.exe /DAppVersion={version}`, упакует
`FB2-Repair-Studio-Setup-v{version}-win64.exe` и `FB2-Repair-Studio-v{version}-win64.zip`,
создаст единый `sha256sums.txt` и опубликует все три файла в GitHub Release.
Тег обязан совпадать с `APP_VERSION` — иначе workflow падает до сборки.
Ручной запуск возможен через GitHub Actions (`workflow_dispatch`), версия — необязательный параметр.

Важные инварианты сборки:
- Не «освобождать» пины `pywebview==6.2.1`, `pythonnet==3.2.1`, `clr_loader==0.3.1` без прогона smoke-теста:
  именно связка webview→pythonnet→clr_loader в `--onedir` самая хрупкая часть.
- В релизный ZIP обязан попадать `<имя_exe>.exe.config` в корне — это делает `build_v2_exe.py`.
- Ранняя очистка `Zone.Identifier` в `app/desktop/launcher.py` должна оставаться **до** любых импортов webview/clr.

## 7. Известные нюансы и ограничения

- Переход v2.2.0 → актуальной версии: у v2.2.0 OTA умел заменять только EXE, а релиз теперь onedir — для этого одного перехода обновление делается вручную (скачать ZIP, распаковать). Начиная с v2.3.1 OTA полностью автоматический.
- Переход v2.3.0 → v2.3.1 выполняется ещё старым двухкликовым механизмом v2.3.0; с v2.3.1 — одним нажатием.
- Подписи кода нет: Windows SmartScreen может предупреждать при первом запуске скачанного EXE. Это нормально для unsigned-сборок.
- Установщик обновляет **ту же** папку, которая записана в `AppId`; при ручной установке путь выбирается на странице «Папка установки». Портативная сборка обновляется собственным механизмом, а не Setup.exe.
- Все установки с общим `AppId` используют одну запись в «Приложениях и возможностях»: повторная установка обновляет предыдущую, а не создаёт дубль.
- Полный живой OTA-переход подтверждён на переходах `2.3.4 → 2.3.5`, `2.3.5 → 2.3.6` и `2.3.6 → 2.3.7` (последний — уже с новым окном обновления и коротким релизным описанием).
- Установщик начиная с 2.3.6 удаляет exe прошлых версий из папки установки (кроме текущего); занятые файлы остаются до следующего запуска.
- Предупреждение в CI про Node.js 20 в экшенах — не блокирует релиз.
- Визуальную проверку блока Resume на всех ширинах (1040/1360/1920) стоит повторить при следующем изменении UI; статическая проверка рендера выполнялась.

## 8. Куда двигаться дальше (предложения)

- Повторная визуальная проверка UI на 1040×680 / 1360 / 1920 и DPI 100–150% после любых правок вёрстки.
- Подпись кода (code signing) для релизов — убирает предупреждения SmartScreen.
- Обновить `actions/*` до версий без Node 20, когда CI начнёт ругаться сильнее предупреждений.
- Расширить регрессию корректора живыми прогонами на новых моделях провайдеров.
