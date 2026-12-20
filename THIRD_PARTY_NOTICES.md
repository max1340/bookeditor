# Сторонние компоненты / Third-party notices

FB2 Repair Studio использует следующие компоненты. Они остаются под своими лицензиями; лицензия приложения (`LICENSE`) их не затрагивает.
FB2 Repair Studio uses the components below. They remain under their own licenses; the application's `LICENSE` does not change them.

## Входят в репозиторий и сборки / Bundled

| Компонент | Где | Лицензия |
|---|---|---|
| Схемы FictionBook 2.x (© 2004 Dmitry Gribov) | `studio_v2/schemas/` | BSD-3-Clause, текст: `studio_v2/schemas/LICENSE.md` |
| Шрифт Manrope | `studio_v2/frontend/fonts/manrope-*.woff2` | SIL Open Font License 1.1 |
| Шрифт JetBrains Mono (© JetBrains s.r.o.) | `studio_v2/frontend/fonts/jetbrains-mono-*.woff2` | SIL Open Font License 1.1 |

Шрифты распространяются по OFL 1.1: их можно встраивать и распространять вместе с программой, но нельзя продавать отдельно, а уведомление об авторских правах и текст лицензии должны сопровождать шрифты. Полный текст лицензии: <https://openfontlicense.org>.

## Библиотеки Python и инструменты / Libraries and tools

Устанавливаются через `requirements.txt` и попадают в сборки; каждая распространяется по лицензии своего автора (в основном MIT, BSD и Apache-2.0):

`lxml`, `charset-normalizer`, `openai`, `httpx`, `Pillow`, `pywebview`, `pythonnet`, `clr_loader`, `customtkinter`, `pymorphy3` (и словари `pymorphy3-dicts-ru`), `pyspellchecker`, `pytest` (только для разработки).

Сборка выполняется с помощью PyInstaller, установщик — Inno Setup 6. Актуальные тексты лицензий смотрите в пакетах соответствующих библиотек и на страницах проектов.
