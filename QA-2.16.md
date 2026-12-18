# QA-2.16 — сводка проверки защиты данных (этап 19)

Отчёт по стресс-тестам и приёмке плана `PLAN-2.16.md` (этап 19) в соответствии с `DESIGN-2.16.md`.
Все тесты выполнялись на синтетических FB2/EPUB во временных изолированных профилях (`FB2RS_TEST_PROFILE`, `APPDATA`/`LOCALAPPDATA`, `library_dir` внутри `tmp_path`) без использования личных книг, настроек и внешних ИИ API.

## 1. Реализация стресс-тестов

* `studio_v2/tests/_stress_worker_2_16.py` — дочерний процесс, запускаемый с `FB2RS_TEST_PROFILE` и `FB2RS_CRASH_POINT` (при срабатывании `durable.crash_point` завершается через `os._exit(86)` без выполнения `finally`).
* `studio_v2/tests/test_stress_2_16.py` — 24 автоматических теста (с таймаутом `60` с на дочерний процесс, повторы ограничены `MAX_RETRIES = 3`). Для каждого сценария наката проверяется дополнительный обрыв самого восстановления (`recovery.mid_action`), два последовательных чистых запуска восстановления (отсутствие оставшихся `op-*.json` и `.part`, совпадение `output_sha256` с диском, читаемость FB2/EPUB, отчёт `integrity.run_integrity_check`, идемпотентность второго запуска).

### Матрица покрытия (18 точек обрыва + пакет + отказы)

| Точка / сценарий | Операция и режим | Поведение при обрыве и восстановлении |
|---|---|---|
| `finalize.before_replace` | Финализация FB2 (новый черновик и повтор поверх подтверждённого) | `roll_back`: `.part` удаляется, новый черновик остаётся черновиком; прежний подтверждённый файл и его `output_sha256` не затронуты |
| `finalize.after_replace` | Финализация FB2 до записи индекса | `recovery.mid_action` → `roll_forward`: индекс обновляется, `output_sha256` совпадает, 2-й запуск не меняет `updated_at` |
| `finalize.after_index` | Финализация FB2 после индекса до закрытия намерения | `recovery.mid_action` → `roll_forward`: намерение закрывается, ровно один итоговый файл |
| `native.after_draft` | Нативный EPUB после `.draft.fb2` (новый черновик и поверх подтверждённого) | `roll_back`: `.part` удаляется, `.draft.fb2` сохранён, прежний подтверждённый EPUB не изменён |
| `native.after_replace_epub` | Нативный EPUB после замены EPUB до переноса `.draft.fb2 → work` | `recovery.mid_action` → `roll_forward`: `.draft.fb2` перенесён в `work`, EPUB читается `EpubArchive`, индекс и `output_sha256` согласованы |
| `native.after_draft_move` | Нативный EPUB после переноса `.draft.fb2 → work` до индекса | `recovery.mid_action` → `roll_forward`: индекс обновлён (после исправления `_classify_files` для N3), EPUB читаем |
| `passport.after_backup` | Смена паспорта (FB2 и нативный EPUB) после копии отката до замены | `roll_back`: `.part` убран, копия отката сохранена, прежний файл и хеш не тронуты |
| `passport.after_file` | Смена паспорта (FB2 и нативный EPUB) после записи файла до переноса и индекса | `recovery.mid_action` → `roll_forward`: перенос папки и запись индекса завершены, `output_sha256` актуален |
| `relocate.mid_moves` | Перенос папки (`plain`, `case_only` через `.relocate`, `shared` с двумя файлами) | `plain` → `roll_back`; `case_only` и `shared` → `recovery.mid_action` → `roll_forward` завершает перенос и пути индекса |
| `relocate.after_move` | Перенос папки при паспорте до записи индекса | `recovery.mid_action` → `roll_forward`: пути и `output_sha256` в индексе согласованы |
| `merge.after_book_0`, `merge.before_alias` | Пакетное слияние авторов (2 книги) + внешняя правка автора после обрыва | `recovery.mid_action` → `roll_forward`: оставшаяся книга доведена, алиас и ровно 1 батч записаны; внешне изменённый автор не затирается; 2-й запуск не дублирует батч |
| `addformat.after_work` | Добавление формата (FB2 → EPUB) после `work/<new_id>.fb2` | `roll_back`: сиротская рабочая копия удалена, исходная книга не затронута |
| `addformat.after_target` | Добавление формата (FB2 → EPUB) после записи файла до `upsert_entry` | `recovery.mid_action` → `roll_forward`: запись `new_id` с общим `work_id` и `output_sha256` создана без дублей |
| `version.before_publish`, `version.after_publish` | Версия рядом с результатом (`preserve_version_outputs=True`) | До публикации старые версии не тронуты; после публикации `book_fixed (2).fb2` читаем как валидный FB2 |
| `convert.after_unlink` | Конвертация (`FB2 → EPUB` и `EPUB → FB2`) после удаления старого файла | `recovery.mid_action` → `roll_forward`: индекс переведён на новый формат/путь/хеш, для `FB2` убрана лишняя `work`-копия |
| `recovery.mid_action` × 3 | 3 обрыва самого восстановления подряд | Эскалация в `conflict` (`too_many_attempts`) без потери файла, разрешение через `recovery_resolve(..., "keep_disk")` |
| `finalize_all_ready` | Пакетная финализация (FB2 + Native EPUB), обрыв на 2-й книге | Первая книга остаётся подтверждённой, вторая восстанавливается, 2-й запуск идемпотентен |
| `ENOSPC` | Предпроверка (`_disk_usage`) и обрыв записи (`os.fsync` с `ENOSPC`) | Ответ `code="no_space"`, `.part` очищен, прежний подтверждённый файл цел; повтор при наличии места успешен |
| Блокировка файла | Имитация `PermissionError` при замене + реальная Windows-блокировка открытым дескриптором | Сохранение отклоняется, подтверждённый файл и индекс не повреждены, `.part` удалён |
| Недоступный путь | Недоступный том при записи (`volume_unavailable`) и при восстановлении (`DiskProbe.available=False`) | Восстановление возвращает `defer` без потери намерения; после возврата пути завершает `roll_forward` |
| Битый индекс | Битый `library.json` с `.prev`, без `.prev` (сборка из сессий/work), запрет записи в повреждённый индекс | Восстановление из `.prev` / сессий без дублирования `library.corrupt-*.json`; `IndexDamagedError` при попытке записи до восстановления |

## 2. Подтверждённые и локально исправленные дефекты

1. **`studio_v2/app/core/recovery.py` (`_classify_files`)**
   * *Симптом:* при обрыве в точке `native.after_draft_move` (N3) восстановление выносило вердикт `defer` (`file_missing_or_unreadable`) вместо `roll_forward`.
   * *Причина:* у нативного черновика `.draft.fb2` уже был на диске до финализации (`before_sha != ""`), и после переноса `os.replace(draft, work)` исходный `.draft.fb2` исчезал, что `_file_state` помечал как `"missing"`.
   * *Исправление:* если `role == "draft"` в состоянии `"missing"`, а `role == "work"` имеет состояние `"new"` с тем же `after_sha` (либо `role == "output"` в состоянии `"new"`), состояние `draft` учитывается как перенесённое (`"new"`).
2. **`studio_v2/app/server/recovery_runner.py` (`_forward_passport`, `_forward_patch`)**
   * *Симптом:* после восстановления обрыва `passport.after_file` в индексе оставались прежние `output_sha256` и `output_size`, вызывая предупреждение `output_hash_mismatch` в проверке целостности; после восстановления `convert.after_unlink` в `FB2` оставалась `work/<id>.fb2`.
   * *Исправление:* в `_forward_passport` при совпадении файла на диске с `after_sha` намерения дописываются `output_sha256`, `output_size`, `size_bytes`; в `_forward_patch` при `op == "convert"` в `fb2` (`work_path == ""`) удаляется служебная `work`-копия.
3. **`studio_v2/app/core/pipeline/engine.py` (`_run_pipeline`, ветка `preserve_version_outputs`)**
   * *Симптом:* при `preserve_version_outputs=True` для `FB2` публикация `publish_adjacent_version(staged_version, version_target)` создавала пустой 0-байтный файл `book_fixed (2).fb2`.
   * *Причина:* `xsd.write_fb2_file` добавляла расширение `.fb2` к `.studio-*.part`, записывая книгу в `.part.fb2`, тогда как `publish_adjacent_version` переименовывала пустой `staged_version` (`.part`).
   * *Исправление:* перед публикацией используется `actual_staged = Path(save_result.path or staged_version)` с очисткой неиспользованного пустого `.part` и сбросом `staged_version = None` после публикации.

## 3. Результаты проверок

| Проверка | Команда | Результат |
|---|---|---|
| Стресс-тесты + восстановление | `python3.13.exe -m pytest studio_v2/tests/test_stress_2_16.py studio_v2/tests/test_recovery_2_16.py -q --tb=short` | `53 passed` (159.94s) |
| Целевая регрессия (`DESIGN-2.16.md` §9) | `python3.13.exe -m pytest studio_v2/tests/test_stress_2_16.py ... studio_v2/tests/test_architecture.py -q --tb=short` | `267 passed` (320.07s) |
| Полный pytest | `python3.13.exe -m pytest -q --tb=short` | `1276 passed, 37 subtests passed` (590.67s) |
| Раннер Studio v2 (`unittest` + `pytest` + `--self-test`) | `python3.13.exe studio_v2/run_tests_v2.py` | `714` unittest + `520` pytest + `--self-test` OK |
| Явный `--self-test` | `python3.13.exe studio_v2/web_ui.py --self-test "$env:TEMP\fb2rs_selftest_19.json"` | `ok: true`, `webview_ready: true`, `clr_ready: true`, 8/8 проверок OK (код 0) |
| Чистота диффа | `git diff --check` | Код 0, замечаний нет |

## 4. Явные ограничения 2.16 (`DESIGN-2.16.md` §10)

* Корзина, история версий и полное резервирование библиотеки в 2.16 не входят.
* Журнал намерений не защищает от физического повреждения носителя или потери питания на ФС без журналирования.
* Перенос папки книги между разными томами не поддерживается (`relocate_book_dir` работает в пределах тома библиотеки).
* Пользовательские папки при каждом старте не сканируются; сторонние `.part`/`.tmp` выявляются только ручной проверкой целостности.
* Механизм самообновления (`updater.apply_windows_update`) не изменялся; обеспечен только флаш записей перед запуском установщика.
