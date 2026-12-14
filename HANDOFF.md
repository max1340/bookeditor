# HANDOFF — передача проекта FB2 Repair Studio

Актуальное состояние на **v2.3.2** (коммит `d52c8b2`, тег `v2.3.2`).
Этот файл — главная точка входа для продолжения работы на другом устройстве.
Исторические журналы ранних этапов: `plan.md`, `implemented_features.md`, `ISSUES_LOG.md`
(они описывают разработку v1/V2 до релизной нумерации 2.3.x; при расхождениях верить этому файлу и `README.md`).

- Репозиторий: https://github.com/max1340/bookeditor
- Ветка разработки: `main`
- Актуальная версия приложения: `APP_VERSION = "2.3.2"` в `studio_v2/app/core/config.py` (единственный источник версии; `studio_v2/app_meta.py` — совместимый фасад)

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

### Опубликованные релизы
| Версия | ZIP | SHA-256 ZIP |
|---|---|---|
| v2.3.0 | `FB2-Repair-Studio-v2.3.0-win64.zip` | `62af5639920c5b696b7b0ec306aacf6c4627023a06fb83c24dcb69194c045041` |
| v2.3.1 | `FB2-Repair-Studio-v2.3.1-win64.zip` | `13699c5634f05628eb396aaaba2b9f4728913d807ef64edfb61b8a911175b92d` |
| v2.3.2 | `FB2-Repair-Studio-v2.3.2-win64.zip` | `404444ff908c27dd8ddb5c6aa2c0cf6ca52781eef6c0628e4d57a6f72c44a12e` |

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
| `studio_v2/updater.py` | Фасад OTA поверх `app/desktop/updater.py` (тот же module-объект): проверка релиза, скачивание с SHA-256, PowerShell-установщик с откатом |
| `studio_v2/app_meta.py` | Фасад: `APP_VERSION`, `GITHUB_REPO` из `app/core/config.py` — единственный источник версии |
| `studio_v2/frontend/` | Интерфейс: `index.html`, `css/*.css`, `js/*.js` (ES-модули), шрифты |
| `studio_v2/build_v2_exe.py` | Сборка PyInstaller (`--onefile` локально / `--onedir` для релиза), пишет `.exe.config` |
| `studio_v2/run_tests_v2.py` | Полный тестовый раннер Studio v2 (юнит-тесты + self-test WebBridge) |
| `studio_v2/tests/` | `test_studio_v2.py`, `test_v23_features.py`, `test_release_backend.py`, `test_ota_and_batch.py`, регрессия корректора |
| `fb2_repair_app.py`, `fb2_preview.py`, `ui_components.py` | Движок и UI старой v1 (Tkinter) — не удалять, на нём часть тестов |
| `run_tests.py`, `tests/` | Тесты v1 |
| `.github/workflows/release.yml` | CI-релиз: тесты → совместимость .NET → onedir-сборка → smoke/self-test → ZIP+SHA → Release |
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
# Полный набор Studio v2: 124 теста + self-test WebBridge
.\.venv\Scripts\python.exe studio_v2\run_tests_v2.py

# Регрессия корректора (54 абзаца)
.\.venv\Scripts\python.exe studio_v2\tests\run_proofread_regression.py

# Тесты старой v1
.\.venv\Scripts\python.exe run_tests.py

# Локальные сборки
.\.venv\Scripts\python.exe studio_v2\build_v2_exe.py --name FB2RepairStudio_v2.3.2            # onefile рядом
.\.venv\Scripts\python.exe studio_v2\build_v2_exe.py --name FB2RepairStudio_v2.3.2 --onedir   # папка для релиза

# Проверки собранного EXE
studio_v2\FB2RepairStudio_v2.3.2\FB2RepairStudio_v2.3.2.exe --smoke-test report.json
studio_v2\FB2RepairStudio_v2.3.2\FB2RepairStudio_v2.3.2.exe --self-test report.json
```

## 6. Как выпустить новый релиз

1. Подними версию в `studio_v2/app/core/config.py` (`APP_VERSION`) и добавь раздел «Что нового» в `README.md`.
2. Прогони `studio_v2\run_tests_v2.py` — всё зелёное.
3. Закоммить в `main` и запушь.
4. Создай аннотированный тег и запушь его — это триггер релиза:

```powershell
git tag -a v2.3.3 -m "FB2 Repair Studio v2.3.3"
git push origin v2.3.3
```

Workflow сам проверит тесты, совместимость Python/pythonnet, соберёт `--onedir`, прогонит
CLR smoke-test с имитацией Mark of the Web и полный self-test, упакует
`FB2-Repair-Studio-v{version}-win64.zip` + `sha256sums.txt` и опубликует GitHub Release.
Тег обязан совпадать с `APP_VERSION` — workflow это проверяет.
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
- Предупреждение в CI про Node.js 20 в экшенах — не блокирует релиз.
- Визуальную проверку блока Resume на всех ширинах (1040/1360/1920) стоит повторить при следующем изменении UI; статическая проверка рендера выполнялась.

## 8. Куда двигаться дальше (предложения)

- Повторная визуальная проверка UI на 1040×680 / 1360 / 1920 и DPI 100–150% после любых правок вёрстки.
- Подпись кода (code signing) для релизов — убирает предупреждения SmartScreen.
- Обновить `actions/*` до версий без Node 20, когда CI начнёт ругаться сильнее предупреждений.
- Расширить регрессию корректора живыми прогонами на новых моделях провайдеров.
