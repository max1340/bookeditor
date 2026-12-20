# FB2 Repair Studio

**Русский** · [English](#english)

Десктопная программа для Windows, которая приводит в порядок электронные книги: чинит кодировку и разметку, ставит правильные тире и кавычки, исправляет опечатки с помощью ИИ и наводит порядок в библиотеке. Каждая правка показана как «Было → Стало», и применяется только то, что вы приняли.

Форматы на входе: **FB2, EPUB, DOCX, TXT, HTML, RTF** (и `.fb2.zip`). На выходе: **FB2 и EPUB**. Книги на русском и английском обрабатываются полностью, остальные языки — только типографикой, без ИИ-правок слов.

> **Статус: открытое тестирование.** Программа в активной разработке и уже пригодна для работы, но ищет ошибки. Исходная книга никогда не меняется без вашего ведома, всё равно держите копии важных файлов. О найденных проблемах пишите в [Issues](https://github.com/max1340/bookeditor/issues). Подсказки для тестировщиков — [ниже](#для-тестировщиков).

## Как это выглядит

Книги на скриншотах (общественное достояние): «Каштанка» А. П. Чехова и «Alice's Adventures in Wonderland» Л. Кэрролла.

| | |
|---|---|
| ![Очередь и выбор сценария](docs/screenshots/02-queue.png)<br>**Очередь и сценарии обработки.** Слева книги и режим, внизу смета перед запуском. | ![Итог обработки](docs/screenshots/04-after-run.png)<br>**Итог обработки.** Сколько мест исправлено, сколько это стоило, кнопки «Открыть книгу» и «Посмотреть правки». |
| ![Правки Было → Стало](docs/screenshots/06-reader.png)<br>**Правки «Было → Стало»** в режиме «В тексте»: каждая правка подсвечена, абзац справа можно поправить вручную. | ![Паспорта книг](docs/screenshots/08-save-passport.png)<br>**Паспорт книги** перед сохранением: название и автор, которые попадут в файл и в имя папки. |
| ![Режим проверки](docs/screenshots/21-review-mode.png)<br>**Режим проверки:** спорные правки по всем книгам очереди по одной, с контекстом и клавишами `A` / `R` / `S`. | ![Расходы на ИИ](docs/screenshots/14-usage.png)<br>**Расходы на ИИ** по дням, книгам и моделям: видно, сколько стоила каждая обработка. |
| ![Библиотека](docs/screenshots/10-library.png)<br>**Библиотека** по авторам: статус, число правок, действия над книгой. | ![Настройки вычитки](docs/screenshots/13-settings-proofread.png)<br>**Настройки.** Каждое поведение, которое касается сети или файлов, включается и выключается отдельно. |

## Содержание

- [Как это выглядит](#как-это-выглядит)
- [Возможности](#возможности)
- [Установка](#установка)
- [Быстрый старт](#быстрый-старт)
- [Как подключить ИИ](#как-подключить-ии)
- [Режимы обработки](#режимы-обработки)
- [Проверка правок](#проверка-правок)
- [Библиотека](#библиотека)
- [Безопасность данных и приватность](#безопасность-данных-и-приватность)
- [Для тестировщиков](#для-тестировщиков)
- [Запуск из исходников](#запуск-из-исходников)
- [Сборка и релизы](#сборка-и-релизы)
- [Структура проекта](#структура-проекта)
- [Лицензия](#лицензия)
- [English](#english)

## Возможности

**Починка без ИИ (работает офлайн)**
- Автоопределение кодировки (UTF-8 с BOM и без, Windows-1251, KOI8-R, CP1252 и др.).
- Исправление вложенных абзацев, битых сносок и ссылок, нормализация структуры FB2.
- Типографика: тире в диалогах, кавычки «ёлочки», пробелы, мягкие переносы.
- Конвертация EPUB, DOCX, TXT, HTML и RTF в валидный FB2 с обложкой и иллюстрациями.
- Итоговый FB2 проверяется локальной XSD-схемой FictionBook. Если проверка не пройдена, исходник не перезаписывается, а рядом сохраняются черновик `_invalid.fb2` и отчёт `.xsd-errors.txt`.

**Корректура с ИИ**
- Модель получает абзацы с контекстом и возвращает точечные правки; весь текст она не переписывает.
- Защита текста: морфологическая проверка (`pymorphy3`) и словарь имён книги не дают заменить падеж, число, имя героя или слова прямой речи. Сомнительное попадает в фильтр «Нужно проверить» и применяется только после вашего решения.
- Стихи, таблицы, эпиграфы, цитаты, сноски и код не склеиваются и не «улучшаются».
- Умная вычитка проверяет только подозрительные абзацы и работает в 3–5 раз быстрее полной.
- Русский и английский профили: свой словарь, типографика и защита имён. Язык определяется автоматически и меняется вручную на карточке книги.

**Работа с очередью и лимитами**
- Умная очередь для бесплатных тарифов: скорость запросов подстраивается под лимиты провайдера, учитывается `Retry-After`; при исчерпании суточного лимита обработка честно останавливается, а «Повторить с ИИ» продолжает с места обрыва.
- Продолжение с места остановки: прогресс сохраняется после каждой порции и хранится 7 дней. «Продолжить» и «Начать заново» доступны на карточке книги.
- Смета перед запуском, учёт токенов и стоимости, окно «Расходы» по дням, книгам и моделям.
- Подсказка «Сменить модель», если текущая часто отказывает; уведомление Windows о завершении пачки.

**Проверка и библиотека**
- «Режим проверки»: спорные правки по всем книгам по одной, с клавишами A / R / S.
- Пакетные действия: «Принять уверенные…», «Сохранить все готовые».
- Библиотека по авторам: черновики и готовые файлы, паспорта книг (название, автор, серия), объединение дублей авторов, проверка целостности, корзина с восстановлением.
- Конвертация между FB2 и EPUB без повторного запуска ИИ; EPUB → EPUB можно править без пересборки: обложка, стили и оглавление остаются нетронутыми.
- Встроенная справка, интерфейс на русском и английском, обновление по одному нажатию с проверкой SHA-256.

## Установка

**Требования:** Windows 10 или 11 (x64) и [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/). В Windows 11 он уже есть, в Windows 10 обычно тоже (ставится вместе с Edge).

1. Откройте [последний релиз](https://github.com/max1340/bookeditor/releases/latest).
2. Скачайте **`FB2-Repair-Studio-Setup-vX.Y.Z-win64.exe`** — установщик без прав администратора. Он ставит программу в `%LOCALAPPDATA%\Programs\FB2 Repair Studio` и создаёт ярлык. Либо скачайте портативный **ZIP** и распакуйте его в любую папку.
3. По желанию сверьте SHA-256 файла со значением в `sha256sums.txt` из того же релиза:

   ```powershell
   Get-FileHash .\FB2-Repair-Studio-Setup-vX.Y.Z-win64.exe -Algorithm SHA256
   ```

4. Запустите программу. Если Windows SmartScreen предупредит о неизвестном издателе (установщик не подписан сертификатом), нажмите «Подробнее» → «Выполнить в любом случае».

Обновления приложение ищет само при запуске и раз в час. О новой версии сообщает значок в шапке. Файл обновления проверяется по SHA-256 до установки, настройки и библиотека при обновлении не затрагиваются.

## Быстрый старт

1. **Добавьте книги:** перетащите файлы или папку в окно либо нажмите «Файлы…» / «Папка…».
2. **Выберите сценарий** в блоке «Что сделать с книгами»: «Быстрая», «Полная с ИИ» или «Без ИИ». Режим «Без ИИ» настройки не требует.
3. Для сценариев с ИИ подключите провайдера в «Настройки → Подключение» ([инструкция ниже](#как-подключить-ии)).
4. Нажмите **«Запустить обработку»**. Остановить и продолжить можно в любой момент.
5. **Просмотрите правки** в списке или в режиме «В тексте»: примите, отклоните или поправьте вручную. Для быстрого разбора спорных мест нажмите «Проверить правки».
6. **Сохраните книгу:** кнопка «Сохранить книгу» или «Сохранить все готовые». Где окажется файл, задаёт «Настройки → Файлы»:
   - **Библиотека** (по умолчанию): `Документы\FB2 Repair Library\Автор\Название`, оригинал копируется в подпапку `backup`;
   - **Рядом**: новый файл с суффиксом `_fixed` рядом с оригиналом;
   - **Заменить**: оригинал обновляется, старая версия сохраняется как `.bak`.

Подробности — во вкладках встроенной справки (кнопка «Справка» в шапке).

## Как подключить ИИ

ИИ нужен только для сценариев «Быстрая» и «Полная с ИИ». Откройте «Настройки → Подключение»:

| Провайдер | Что нужно |
|---|---|
| **OpenRouter** | Ключ с [openrouter.ai/keys](https://openrouter.ai/keys). Есть бесплатные и недорогие модели (DeepSeek, Qwen и др.), можно выбрать конкретного хоста модели. |
| **Google Gemini** | Ключ из [Google AI Studio](https://aistudio.google.com/apikey). |
| **Локальный сервер** | LM Studio, Ollama, Atomic Chat, llama.cpp или vLLM на вашем компьютере. Ключ не нужен, книга не покидает компьютер. |
| **Свой сервер** | Любой OpenAI-совместимый сервис: ключ и адрес в «Расширенные → Адрес сервера». |

Нажмите «Проверить подключение», затем выберите модель (быстрый выбор доступен по плашке ИИ в шапке).

Рекомендации по локальным моделям: от `7B` с квантованием `Q4_K_M` и выше (например, Qwen 3 / 4, Gemma 3 / 4); для длинных книг лучше `14B–35B`. Если ответы обрываются, увеличьте время ожидания до 180–300 секунд или включите «Ускоренный режим ответа».

## Режимы обработки

| Режим | Что делает | Когда выбирать |
|---|---|---|
| **Быстрая починка** | Офлайн-очистка, затем умная вычитка: ИИ получает только подозрительные абзацы | На каждый день |
| **Полная с ИИ** | Каждый абзац идёт в модель; склейка разорванных строк, скрытые главы, перепроверка спорных правок | Неаккуратные сканы, важные книги |
| **Только типографика** | Кодировка, разметка, тире, кавычки, пробелы; нейросеть не используется | Быстро и бесплатно |

Отдельные этапы можно включать и выключать вручную — появится метка «Свой набор».

## Проверка правок

После обработки каждая правка видна как «Было → Стало», с категорией: корректура, типографика, главы, переносы, ссылки, данные книги. Правку можно принять, отклонить, отменить или поправить вручную.

**Режим проверки** разбирает спорные места по всем книгам очереди подряд: `A` — принять, `R` — отклонить, `S` — пропустить, `Ctrl+Z` — отменить, `Esc` — выйти. Кнопки «Принять такие же» и «Принять всё по книге» ускоряют работу, а после перезапуска программы проверку можно продолжить.

Статус обработки честный: «Обработано с ИИ», «Обработано без ИИ», «Частично вычитано» (лимит или сбой провайдера) или «Ошибка». Для частично вычитанных книг есть «Повторить с ИИ», решения при этом сохраняются.

## Библиотека

Готовые книги раскладываются по авторам. В режиме «Библиотека» после обработки остаётся **черновик**, и готовый файл создаётся при сохранении. Перед записью программа показывает паспорт книги (название, автор, серия): подтверждённые значения попадают в файл и в имя папки.

Кнопка «Порядок в библиотеке» открывает:
- **Паспорта книг:** исправление названий, недостающих авторов и серий, расхождений между форматами одной книги;
- **Авторов:** объединение одного автора, записанного по-разному;
- **Целостность:** проверка, что файлы на месте и не повреждены (только чтение).

Удалённые из библиотеки книги попадают в **Корзину**, откуда их можно восстановить вместе с историей правок.

## Безопасность данных и приватность

- Исходный файл не изменяется без вашего решения: режим «Заменить» делает резервную копию `.bak`, режим «Библиотека» хранит оригинал в `backup`. Если файл на диске изменила другая программа, перезапись останавливается.
- Записи делаются атомарно, а незавершённые операции после сбоя восстанавливаются при следующем запуске.
- Все данные приложения лежат в `%APPDATA%\FB2RepairStudio`: настройки, чекпоинты, индекс библиотеки, журналы. Сами книги — в папке библиотеки (по умолчанию `Документы\FB2 Repair Library`).
- **Облачные провайдеры получают текст абзацев книги.** Если это неприемлемо, используйте локальную модель или режим «Без ИИ». API-ключи хранятся на вашем компьютере, в журналы не попадают.
- Телеметрии и аналитики нет. Сетевые запросы идут только в трёх случаях: к выбранному вами ИИ-провайдеру, к GitHub за обновлениями и — при поиске недостающего автора или названия в «Паспортах книг» — к поисковику и книжным каталогам (DuckDuckGo, FantLab, Open Library, Google Books). Туда уходят название книги и, если известен, автор, но не её текст. Этот поиск не зависит от ИИ и отключается в «Настройки → Вычитка → Искать недостающего автора в интернете».

## Для тестировщиков

Спасибо, что помогаете! Пожалуйста, не выкладывайте установщик и сборки на другие сайты: ссылайтесь на [официальные релизы](https://github.com/max1340/bookeditor/releases) (см. [Лицензию](#лицензия)). Больше всего нужны:
- **Реальные книги** из вашей коллекции: сканы с OCR, кривые кодировки, EPUB из разных источников, большие тома, книги с поэзией и таблицами.
- **Разные провайдеры и модели**, особенно бесплатные тарифы и локальные модели: как ведёт себя очередь при лимитах.
- **Сценарии вокруг сохранения:** остановка и продолжение, закрытие во время обработки, режимы «Библиотека» / «Рядом» / «Заменить», корзина, объединение авторов.
- **Установка и обновление:** чистая установка, обновление поверх, портативный ZIP, поведение антивируса.

### Как сообщить об ошибке

Создайте [issue](https://github.com/max1340/bookeditor/issues/new) и укажите:
1. версию программы (**Настройки → Общие**) и версию Windows;
2. что вы делали, что ожидали и что получили; скриншот, если ошибка видна на экране;
3. формат и язык книги, провайдера и модель (если участвовал ИИ);
4. журнал: **Настройки → Общие → «Папка с логами»** (файл `fb2_repair_studio.log`) или кнопка «Данные о системе» для краткой сводки. Ключи в журнале маскируются, но перед публикацией всё равно просмотрите его.

**Не прикладывайте книги, защищённые авторским правом**, если можете обойтись фрагментом или названием и номером абзаца.

## Запуск из исходников

Нужны Windows, Python 3.13+ и WebView2 Runtime.

```powershell
git clone https://github.com/max1340/bookeditor.git
cd bookeditor
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python studio_v2\web_ui.py                    # окно приложения (WebView2)
python studio_v2\web_ui.py --browser          # интерфейс в системном браузере
python studio_v2\web_ui.py --headless-server  # только локальный сервер, адрес выводится в консоль
```

### Тесты

```powershell
python -m pytest -q --tb=short                        # весь набор
python studio_v2\run_tests_v2.py                      # unit-тесты Studio v2 + self-test
python studio_v2\tests\run_proofread_regression.py    # регрессия guard-фильтра корректора
```

## Сборка и релизы

```powershell
python studio_v2\build_v2_exe.py --name FB2RepairStudio_v2.X.Y --onedir   # PyInstaller, папка с _internal
```

Установщик собирается Inno Setup 6 (`installer/setup.iss`). Релиз публикует GitHub Actions по тегу `vX.Y.Z` (`.github/workflows/release.yml`): тесты, сборка, CLR smoke-тест, установщик, портативный ZIP и `sha256sums.txt`. Тег должен совпадать с `APP_VERSION` в `studio_v2/app/core/config.py`.

Версию, `CHANGELOG.md` и тег выпускает скрипт, руками их править не нужно: заметки пишутся в `RELEASE_NOTES.md`, затем

```powershell
python scripts/release.py --bump patch -m "Краткое описание"
```

История изменений — в [CHANGELOG.md](CHANGELOG.md).

## Структура проекта

Актуальный продукт — `studio_v2/`: чистое ядро без UI (`app/core`), локальный HTTP/SSE-сервер (`app/server`), обвязка Windows (`app/desktop`) и статический фронтенд без сборщика (`frontend/`). В корне остался прежний Tkinter-интерфейс v1, он поддерживается тестами. Карта слоёв и правила для разработчиков — в [AGENTS.md](AGENTS.md).

## Лицензия

Исходный код открыт для чтения, а программа **бесплатна для личного некоммерческого использования**. Можно устанавливать и запускать её у себя, изучать код и менять его для себя. **Нельзя** распространять программу или её изменённые версии (форки, перепаковки, зеркала), использовать код в других проектах и применять программу в коммерческих целях без письменного разрешения автора. Делиться ссылкой на этот репозиторий можно и нужно. Полный текст — в [LICENSE](LICENSE), лицензии сторонних компонентов — в [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Нужно разрешение? Напишите в [Issues](https://github.com/max1340/bookeditor/issues).

---

# English

**FB2 Repair Studio** is a Windows desktop app that cleans up e-books: it fixes encoding and markup, applies proper dashes and quotes, corrects typos with the help of AI, and keeps your library tidy. Every change is shown as “Before → After”, and only what you accept is applied.

**Input:** FB2, EPUB, DOCX, TXT, HTML, RTF (and `.fb2.zip`). **Output:** FB2 and EPUB. Russian and English books are fully supported; other languages get typography fixes only, with no AI word edits. The interface is available in Russian and English (switch it in *Settings → General*).

> **Status: open testing.** The app is under active development and already usable, but we are hunting bugs. Your original book is never changed without your say-so, still keep copies of important files. Please report problems in [Issues](https://github.com/max1340/bookeditor/issues).

## Features

- **Offline repair, no AI needed:** encoding detection, markup and footnote fixes, dialogue dashes, quotes, spacing, conversion of EPUB/DOCX/TXT/HTML/RTF to valid FB2. The result is validated against the official FictionBook XSD; if validation fails, your original is left untouched.
- **AI proofreading with safeguards:** the model returns targeted edits, not a rewrite. Morphological checks and the book's name dictionary block changes to grammatical case, numbers, character names and direct speech. Uncertain edits go to “Needs review” and apply only after your decision. Poems, tables, epigraphs, quotes and footnotes are left alone.
- **Smart or full proofreading:** smart mode checks only suspect paragraphs (3–5× faster), full mode checks everything and double-checks uncertain edits.
- **Rate-limit aware queue:** adapts request speed to provider limits (including `Retry-After`), stops honestly when a daily quota is exhausted, and “Retry with AI” continues from where it stopped. Progress is saved after every batch and kept for 7 days.
- **Costs under control:** estimate before you run, token and cost tracking, a “Usage” window by day, book and model.
- **Review mode:** go through disputed edits across all queued books one by one with the keys `A` accept, `R` reject, `S` skip, `Ctrl+Z` undo, `Esc` exit.
- **Library:** author folders, drafts and finished files, book passports (title, author, series), duplicate author merging, integrity check, a trash with restore, FB2 ⇄ EPUB conversion without re-running AI, and EPUB → EPUB editing without rebuilding (cover, styles and table of contents stay intact).
- **In-app guide and one-click updates** with SHA-256 verification.

## Installation

**Requirements:** Windows 10 or 11 (x64) and the [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) (preinstalled on Windows 11 and usually on Windows 10).

1. Open the [latest release](https://github.com/max1340/bookeditor/releases/latest).
2. Download **`FB2-Repair-Studio-Setup-vX.Y.Z-win64.exe`** (installs per user, no admin rights needed) or the portable **ZIP**.
3. Optionally verify the SHA-256 hash against `sha256sums.txt` from the same release.
4. If Windows SmartScreen warns about an unknown publisher (the installer is not code-signed), click “More info” → “Run anyway”.

## Quick start

1. Drag books or a folder into the window, or use “Files…” / “Folder…”.
2. Pick a preset: **Fast**, **Full AI** or **No AI** (the last one needs no setup).
3. For AI presets, connect a provider in *Settings → Connection*:

   | Provider | What you need |
   |---|---|
   | OpenRouter | a key from [openrouter.ai/keys](https://openrouter.ai/keys); free and low-cost models available |
   | Google Gemini | a key from [Google AI Studio](https://aistudio.google.com/apikey) |
   | Local server | LM Studio, Ollama, Atomic Chat, llama.cpp or vLLM on your PC; no key, your book stays on your computer |
   | Custom | any OpenAI-compatible service (key plus *Advanced → Server URL*) |

4. Click **Start processing**. You can stop and resume at any time.
5. Review the edits (list or “In text” view), or use **Review edits** for disputed ones.
6. Click **Save book** or **Save all ready**. *Settings → Files* decides where the result goes: **Library** (default, the original is kept in `backup`), **Sidecar** (`_fixed` file next to the original) or **Replace** (original updated, old version kept as `.bak`).

## Privacy and safety

- Cloud providers receive the text of book paragraphs. Use a local model or the “No AI” preset if that is not acceptable. API keys are stored locally and never written to logs.
- No telemetry or analytics. Network requests go only to your chosen AI provider, to GitHub for update checks, and, when looking up a missing author or title in “Book passports”, to a search engine and book catalogs (DuckDuckGo, FantLab, Open Library, Google Books). Those lookups send the book title and, if known, the author, never the book text. They work without AI and can be turned off in *Settings → Proofreading → Look up missing authors online*.
- App data lives in `%APPDATA%\FB2RepairStudio`; books go to `Documents\FB2 Repair Library` by default.
- Writes are atomic, and interrupted operations are recovered at the next launch. If another program changes a file on disk, the overwrite stops instead of clobbering it.

## For testers

We especially need: real books from your collection (OCR scans, odd encodings, EPUBs from different sources, large volumes, poetry and tables), different providers and models (especially free tiers and local models), stop/resume and save-mode scenarios, and clean install / update / portable ZIP checks.

**To report a bug**, open an [issue](https://github.com/max1340/bookeditor/issues/new) with: the app version (*Settings → General*) and your Windows version; what you did, what you expected and what happened (a screenshot helps); the book format and language, plus provider and model if AI was involved; and the log (*Settings → General → “Logs folder”*, file `fb2_repair_studio.log`). Keys are masked in logs, but please skim the file before posting. Please do not attach copyrighted books; a short excerpt is enough.

## Running from source

Requires Windows, Python 3.13+ and the WebView2 Runtime.

```powershell
git clone https://github.com/max1340/bookeditor.git
cd bookeditor
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python studio_v2\web_ui.py
```

Tests: `python -m pytest -q --tb=short`. Project layout and layer rules are described in [AGENTS.md](AGENTS.md); the release history is in [CHANGELOG.md](CHANGELOG.md).

## License

The source code is open for reading, and the app is **free for personal, non-commercial use**. You may install and run it, study the code and modify it for yourself. You may **not** redistribute the app or modified versions of it (forks, repackaged builds, mirrors), reuse the code in other projects, or use it commercially without the author's written permission. Sharing a link to this repository is welcome. See [LICENSE](LICENSE) for the full text and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for third-party components. Need permission? Ask in [Issues](https://github.com/max1340/bookeditor/issues).
