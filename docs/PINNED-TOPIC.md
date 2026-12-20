# Закреплённая тема: FB2 Repair Studio, открытое тестирование

> Готовый текст для форума и для закреплённого issue на GitHub. Номер версии в тексте не указан: актуальная всегда по ссылке «последний релиз».

---

## FB2 Repair Studio: бесплатная программа для починки и корректуры электронных книг (тестирование)

**Что это.** Программа для Windows: чинит кодировку и разметку FB2/EPUB/DOCX/TXT/HTML/RTF, ставит правильные тире и кавычки, исправляет опечатки с помощью ИИ и раскладывает книги по авторам. Каждая правка показана как «Было → Стало», применяется только принятое вами. Исходная книга остаётся нетронутой.

**Скачать:** [последний релиз](https://github.com/max1340/bookeditor/releases/latest) (`Setup.exe` или портативный ZIP). Описание, быстрый старт и подключение ИИ: [README](https://github.com/max1340/bookeditor#readme).

**Бесплатно для личного использования.** Распространять программу, делать форки и использовать код в других проектах без разрешения автора нельзя ([лицензия](https://github.com/max1340/bookeditor/blob/main/LICENSE)). Пожалуйста, не перезаливайте установщик на другие сайты, давайте ссылку на релизы.

### Что можно проверить без настройки

Сценарий **«Без ИИ»** работает сразу после установки: кодировка, разметка, тире, кавычки, конвертация в FB2/EPUB. Для остального нужен ключ ИИ-провайдера (OpenRouter, Google Gemini) или локальная модель (LM Studio, Ollama). Подробности — в README.

### Известные ограничения

- **Только Windows 10/11 (x64).** Нужен WebView2 Runtime (в Windows 11 он есть).
- **Установщик не подписан сертификатом.** SmartScreen может показать «Неизвестный издатель»: «Подробнее» → «Выполнить в любом случае». Проверить файл можно по `sha256sums.txt` из релиза. Если ваш антивирус блокирует файл, напишите, какой именно и что он говорит.
- **Полностью поддержаны русский и английский.** Для других языков работает только типографика, ИИ слова не правит.
- **Результат:** FB2 и EPUB. Вывод в Kindle-форматы (AZW3/MOBI) не включён.
- **Облачные ИИ получают текст абзацев книги.** Если это неприемлемо, используйте локальную модель или «Без ИИ».
- **Бесплатные тарифы упираются в лимиты.** Программа подстраивает скорость и при исчерпании суточного лимита честно останавливается; «Повторить с ИИ» продолжит с места обрыва.
- **Поиск недостающего автора в интернете** (DuckDuckGo, FantLab, Open Library, Google Books) уходит с названием и автором книги, но без текста. Работает и без ИИ, выключается в «Настройки → Вычитка».
- Это тестовая версия: делайте копии важных файлов.

### Что особенно хочется проверить

1. Ваши реальные книги: сканы с OCR, странные кодировки, EPUB из разных источников, большие тома, стихи и таблицы.
2. Разные модели и провайдеры, особенно бесплатные и локальные.
3. Остановка и продолжение, закрытие во время обработки, режимы сохранения «Библиотека» / «Рядом» / «Заменить».
4. Чистая установка, обновление поверх, портативный ZIP.

### Как сообщить об ошибке

Создайте [issue по шаблону](https://github.com/max1340/bookeditor/issues/new/choose): нужны версия программы, версия Windows, провайдер и модель, формат книги и журнал (**Настройки → Общие → Папка с логами**, файл `fb2_repair_studio.log`). **Не прикладывайте книги, защищённые авторским правом.**

Идеи и вопросы тоже приветствуются: там же, шаблон «Идея или отзыв».

---

## English version (short)

**FB2 Repair Studio** is a free Windows app that repairs e-books (FB2, EPUB, DOCX, TXT, HTML, RTF), fixes typography, proofreads with AI and organizes your library. Every change is shown as “Before → After”, and your original file stays untouched.

**Download:** [latest release](https://github.com/max1340/bookeditor/releases/latest). Docs and quick start: [README](https://github.com/max1340/bookeditor#readme). Free for personal use; redistribution and forks are not allowed without permission ([license](https://github.com/max1340/bookeditor/blob/main/LICENSE)).

**Known limitations:** Windows 10/11 only; the installer is not code-signed (SmartScreen warning); Russian and English are fully supported, other languages get typography only; output is FB2 and EPUB; cloud AI providers receive paragraph text; the optional online author lookup sends the title and author to a search engine and catalogs (can be turned off in *Settings → Proofreading*); this is a test build, so keep backups.

**Report bugs** via the [issue template](https://github.com/max1340/bookeditor/issues/new/choose): app and Windows version, provider and model, book format, and the log (*Settings → General → Logs folder*). Please do not attach copyrighted books.
