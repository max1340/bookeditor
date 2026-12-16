# FB2 Repair Studio (`d:\bookeditor`)

Прочитай [AGENTS.md](AGENTS.md) как карту проекта и правила слоёв.

## Обязательное правило релиза и коммита

Для любого выпуска релиза / пуша новой версии **всегда** используй `RELEASE_NOTES.md` + `python scripts/release.py`:
1. Запиши изменения для пользователя в `RELEASE_NOTES.md` (`### Новое`, `### Интерфейс`, `### Исправлено`).
2. Запусти `python scripts/release.py --bump patch -m "..."` (или `--bump minor` / `X.Y.Z`, добавив новые файлы через `--add ...`).
3. Не редактируй вручную `APP_VERSION`, `CHANGELOG.md`, `installer/whatsnew.iss`, не делай `git add -A` и не ставь теги вручную — скрипт делает всё сам и очищает `RELEASE_NOTES.md`.
