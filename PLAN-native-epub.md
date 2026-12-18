# Дизайн: нативный контур EPUB → EPUB (`native_epub`)

Статус: реализовано (v2.15.x) и доработано по итогам ревью в v2.15.5 (см. PLAN-native-epub-fixes.md). Пути ниже — от `studio_v2/`.

## 1. Что сейчас (как есть)

```
EPUB ─ _epub_to_fb2_v2 (fb2.py:2326) ─▶ FB2-дерево ─ этапы engine ─▶ editor_xml (сессия/библиотека)
      ─ write_book ─▶ work/<id>.fb2 (XSD) ─ export_epub (export/epub.py) ─▶ новый EPUB
```
Потери: пересобираются CSS/шрифты/оглавление, внутренние ссылки и сноски переписываются, из
архива берётся только одна обложка, DRM-проверка отвергает даже обфускацию шрифтов.
Редактируемыми остаются только «листовые» `<p>` (`iter_editable_paragraphs`: `if list(p): continue`),
все решения по правкам (`set_edit_decision`, `_commit_root_to_item`) работают на FB2 `editor_xml`.

## 2. Идея: проекция, а не конвертация

Нативный режим **не меняет пайплайн и экран правок**. Движок и UI по-прежнему видят
FB2-подобное дерево, но это *проекция* EPUB: каждому текстовому блоку XHTML соответствует один
листовой `<p>` с атрибутом-привязкой. Исходный архив остаётся эталоном; при сохранении
изменённый текст блоков точечно вносится в исходный XHTML (правка на уровне байтов
текстовых узлов), всё остальное копируется как есть.

```
EPUB ─ EpubArchive ─ OPF ─ xhtml.tokenize ─▶ Block/TextSlot ─▶ projection (FB2-дерево + ref)
                                                               │  этапы engine (без структурных)
    исходный архив ◀─ write_native_epub ◀─ reconcile(diff→slots)◀┘  editor_xml
```

### Какие этапы работают в native_epub

| Этап (id / подпись RU) | native | Как |
|---|---|---|
| encoding / «Символы» | да | байты не трогаем; бинарники проекции (обложка) выносятся/возвращаются как обычно |
| structure / «Разметка» | только типографика | `deterministic_pass` (unwrap/split/orphan/empty/сноски) **не выполняется**: структура EPUB — источник истины |
| ocr / «Переносы» | да | `_merge_elements` вызывает хук; склейка применяется к XHTML только для соседних простых блоков (см. §4.5), иначе правка откатывается |
| headings / «Главы» | нет (skipped, detail «оглавление и главы остаются как в оригинале») | nav/NCX не пересобираются |
| metadata / «О книге» | да | правка полей title-info → точечный патч `content.opf` |
| proofread / «Вычитка» | да | правка текста блоков, внутри ссылок/сносок — запрещена (protected slots) |
| save / «Готово» | `write_native_epub` | вместо `write_book` → XSD → `export_epub` |

## 3. Модули (`app/core/formats/epub_native/`, чистый Python, только stdlib + lxml)

Версия контракта: `EXTRACTOR_VERSION = 1` (меняется при любом изменении нумерации блоков/слотов).

### 3.1 `errors.py`
```python
@dataclass(frozen=True)
class ImportIssue:
    code: str          # not_zip | drm | container_missing | container_fallback | opf_missing |
                       # opf_unreadable | spine_empty | spine_item_missing | unsafe_path |
                       # duplicate_member | mimetype_fixed | encoding_guess | doc_unreadable | empty_book
    severity: str      # "error" | "warning"
    member: str = ""
    detail: str = ""
    def text(self, lang="ru") -> str          # через i18n.tr("epub.issue.<code>")
    def to_dict(self) -> dict                 # {code, severity, member, detail}
class NativeEpubError(Exception):             # .issues: tuple[ImportIssue, ...]; .code = первая error-проблема
```
Совместимость: `stats["import_warnings"]` остаётся `list[str]` (тексты), плюс новое `stats["import_issues"]: list[dict]`.

### 3.2 `archive.py`
```python
class EpubArchive:
    path: Path; sha256: str; names: list[str]          # порядок как в исходном ZIP
    infos: dict[str, zipfile.ZipInfo]; issues: list[ImportIssue]
    @classmethod open(path) -> EpubArchive              # NativeEpubError: not_zip | drm
    read(name) -> bytes
    find(name) -> str | None                            # точное, затем регистронезависимое (однозначное)
    resolve(base_dir, href) -> str | None               # unquote, без #/? , normpath; None при выходе за корень (unsafe_path)
    opf_member -> str                                   # container.xml без учёта регистра; fallback: первый *.opf
    close()
```
DRM: `META-INF/encryption.xml` допустим, если все `EncryptedData` — обфускация шрифтов
(`http://www.idpf.org/2008/embedding`, `http://ns.adobe.com/pdf/enc#RC`); иначе `drm`.
Парсинг XML: `resolve_entities=False, no_network=True`.

### 3.3 `opf.py`
```python
@dataclass(frozen=True) class OpfItem: id, href, member, media_type, properties: tuple[str,...]
@dataclass class OpfMetadata: title: str; creators: list[Creator]; description: str; language: str; identifier: str
@dataclass class OpfData:
    member: str; version: str; items: dict[str, OpfItem]; spine: list[OpfItem]   # только HTML-документы, без дублей
    metadata: OpfMetadata; cover_member: str; nav_member: str; ncx_member: str
parse_opf(archive) -> OpfData            # битые item/itemref → ImportIssue(spine_item_missing), не исключение
patch_opf_metadata(opf_bytes, changes: dict[str,str], *, creators=None) -> tuple[bytes, list[str]]
```
`patch_opf_metadata` правит только текст существующих `dc:title|dc:creator|dc:description`
(и `opf:file-as` у creator), остальные байты не трогает. Поле пропускается, если новое значение
пустое/плейсхолдер («Unknown», «Неизвестен», «Без названия», «Anonymous») или равно старому.
Нет элемента и значение валидно → вставка перед `</metadata>`. Возвращает список реально записанных полей.

### 3.4 `xhtml.py` — токенизатор и точечный патч
```python
@dataclass(frozen=True) class TextSlot: start:int; end:int; raw:str; protected:bool
@dataclass class Block:
    ordinal:int; tag:str; slots:list[TextSlot]; text:str       # text = нормализованный плоский текст блока
    chars: list[CharRef]                                        # на каждый символ text: (slot_idx|None, raw_start, raw_end)
    open_start:int; close_end:int; attrs:str; has_id:bool; parent_key:int
decode_document(raw: bytes) -> tuple[str, str]                  # (текст, кодировка): BOM/XML-decl/meta charset/utf-8/cp1251 fallback → ImportIssue(encoding_guess)
extract_blocks(doc: str) -> list[Block]
plan_patch(block: Block, new_text: str) -> PatchPlan | None     # None → нельзя (причина в plan.reason)
apply_patches(doc: str, patches: list[tuple[int,int,str]]) -> str
tag_skeleton(doc: str) -> list[str]                             # последовательность токенов тегов (для проверки целостности)
```
Правила:
* Токены: комментарии, CDATA, PI, doctype, теги с кавычечными атрибутами. Текст между тегами — слоты.
* Листовой блок = элемент из `{p,h1–h6,li,dt,dd,blockquote,figcaption,caption,td,th,div}`, не содержащий других таких.
  Исключены поддеревья `head, script, style, svg, math, pre, nav, code`-блоки и `epub:type∈{toc,landmarks,page-list}`.
* Плоский текст: HTML/XML-сущности раскрыты, пробельные серии → один пробел (символ несёт
  `raw`-диапазон всей серии), края блока обрезаны. `<br/>` → виртуальный `"\n"` без слота.
* `protected`: слот внутри `a`, `code`, `kbd`, `script`, `ruby`; либо внутри `sup/sub` в ссылке.
* `plan_patch`: `difflib.SequenceMatcher(autojunk=False)` по символам; каждый hunk должен лежать
  целиком в одном незащищённом слоте (вставка — в слот символа слева, иначе справа); виртуальные
  символы и границы между слотами не правятся. **Всё или ничего на блок.** Новый текст экранируется
  (`& < >`), исходные сущности вне hunk не трогаются.

### 3.5 `projection.py`
```python
NATIVE_NS = "urn:fb2repair:native"; ATTR_REF = "{urn:fb2repair:native}ref"       # "<doc_idx>.<ordinal>"
@dataclass class NativeProjection:
    tree: etree._ElementTree; baseline: dict[str, str]    # ref → исходный плоский текст
    sig: str                                              # sha256(source_sha + EXTRACTOR_VERSION)
    docs: list[DocInfo]; issues: list[ImportIssue]; cover: tuple[bytes, str] | None
build_projection(archive, opf, *, fallback_title) -> NativeProjection
```
Дерево: `FictionBook/description/title-info` (авторы через `parse_author_name`, `book-title`,
`annotation`, `lang`, `coverpage`+`binary` из реальной обложки) + `body` с `section` на документ
spine (`title/p` — подпись из NCX/nav → первый заголовок → имя файла; без `ref`, не редактируется)
и листовыми `<p ref="…">`. Блоки без текста не проецируются.

### 3.6 `reconcile.py`
```python
@dataclass class SkippedEdit: ref: str; chapter: str; reason: str; before: str; after: str
@dataclass class ReconcileResult: patches: dict[str, list[tuple[int,int,str]]]  # member → правки
    merges: list[...]; skipped: list[SkippedEdit]; changed_blocks: int; meta_changes: dict
reconcile(archive, opf, projection_root, baseline: NativeProjection-like) -> ReconcileResult
revert_unmappable(root, skipped)         # вернуть в проекции исходный текст, чтобы экран = результату
```
Склейка (Переносы): в проекции правая `<p>` исчезла, левая получила `native:merged="ref,…"`.
Допустимо, если блоки соседние, одного тега и родителя, правый без `id`, без защищённых слотов и
с единственным слотом, и текст левого = join(левый, правый) по правилам `hw.merge_texts`. Тогда
патч левого + удаление правого блока (байты открывающего…закрывающего тега). Иначе — откат,
запись в `skipped(reason="merge_unsafe")`.

### 3.7 `writer.py`
```python
@dataclass class NativeExportResult: ok, path, message, errors: tuple, warnings: tuple,
    changed_blocks: int, skipped: tuple[SkippedEdit,...], metadata_written: tuple[str,...], issues: tuple
write_native_epub(baseline_path, projection_xml, target, *, fallback_title="") -> NativeExportResult
```
Алгоритм: открыть архив → `reconcile` → `.part` рядом с target → `mimetype` первым без сжатия
(байты исходные; если нет/не первый/сжат — исправить и `mimetype_fixed`) → остальные члены в
исходном порядке с исходным `compress_type`, `date_time`, `external_attr`, комментарием; изменены
только затронутые главы и OPF → **проверка**: все имена на месте; у неизменённых членов CRC
совпадает; у изменённых глав `tag_skeleton` идентичен (кроме удалённых при склейке блоков);
OPF разбирается → `os.replace`. Любая ошибка проверки → target не создаётся/не портится.

### 3.8 `document.py`
```python
class NativeEpubDocument(BookDocument):      # format_id = "epub_native"
    load(path) -> NativeEpubDocument; iter_paragraphs(); apply_edits(edits); validate(); metadata(); save(target)
    projection_xml() -> str; sig: str; issues
find_baseline(candidates: Iterable[Path], expected_sha: str) -> Path | None
write_metadata_only(epub_path, *, title, first_name, last_name, backup_path) -> dict   # аналог fb2_meta
```
`base.get_document_format(path, mode="fb2_pipeline")` возвращает `NativeEpubDocument` при `mode="native_epub"`.

## 4. Режим, чекпоинты, библиотека

### 4.1 Режим (`formats/registry.py`)
```python
PIPELINE_FB2 = "fb2_pipeline"; PIPELINE_NATIVE_EPUB = "native_epub"
resolve_pipeline_mode(source_path, output_format, *, native_enabled: bool, forced: str = "") -> str
```
`native_epub` ⇔ источник `.epub` ∧ результат `epub` ∧ (`native_enabled` ∨ `forced=="native_epub"`) ∧ `forced != "fb2_pipeline"`.
Настройка `epub_native` (bool, по умолчанию `true`) в `SettingsStoreV2`; миграций нет — отсутствие ключа = `true`.
У книги EPUB без явного выбора формата результат по умолчанию — EPUB (нативно); явный выбор FB2/AZW3 даёт `fb2_pipeline`.
Переключатель в настройках выключен → прежнее поведение (формат по умолчанию из настроек).

### 4.2 Чекпоинты (Resume)
* `make_preprocess_fingerprint(..., pipeline_mode="fb2_pipeline")` — ключ `pipeline_mode` добавляется в payload
  **только** при `native_epub`, поэтому старые отпечатки FB2 не меняются.
* В `extra` чекпоинта: `pipeline_mode`, `native_sig`. `process_file` при восстановлении снимка проверяет
  `NativeEpubDocument.load(path).sig == native_sig`; несовпадение (файл заменён, версия экстрактора) → снимок не берётся, прогон с нуля.
* Снимок — XML проекции (как сейчас через `_serialize_tree_with_binaries`); привязка `ref` в нём сохраняется.
* `CHECKPOINT_VERSION` не меняется (поля добавочные).
* `resume_info` получает `pipeline_mode`; режим из чекпоинта главнее настройки.

### 4.3 Сохранение и библиотека
* `state._write_item_book`: `native_epub` → `write_native_epub(baseline, xml, target)`; `work/<id>.fb2` хранит XML проекции (без XSD).
* Baseline: источник, если SHA совпал → `backup_path` → ошибка `native_baseline_missing` («Исходный EPUB не найден — выберите его заново»).
* Запись `LibraryStore`: `pipeline_mode`, `native_sha256` (аддитивно; `patch_entry`/`upsert_entry` уже принимают произвольные поля).
* «Сохранено / Не сохранено» — прежняя логика `_unsaved`/`saved_current`; пропущенные правки (`skipped`) не делают книгу «несохранённой».
* Метаданные из диалога «Данные книги»: `_meta_edit_target` для native → `epub_native.write_metadata_only`.

### 4.4 Экран правок
Карточки прежние. `chapter` — подпись главы из NCX/nav; в `extra` карточки `native_ref`/`file` (имя файла главы) показывается подсказкой.
Правки, которые нельзя перенести (`SkippedEdit`), откатываются в проекции и перечисляются в `stats["native_skipped"]` с кратким итогом в «Готово».

### 4.5 Ограничения v1 (честно)
Заголовки/оглавление не пересобираются; склейка переносов — только простые соседние блоки; правки в тексте ссылок и сносок
запрещены; блоки `pre`/`code` не редактируются; `ocr`-хук и `headings` в native реализованы по таблице §2.

## 5. UI (минимум)
* Настройки → блок вывода: переключатель «EPUB → EPUB без пересборки» (RU/EN), подпись-подсказка.
* Очередь: у EPUB-книги с native метка «EPUB → EPUB · вёрстка сохраняется» (поле `pipeline_mode` в сериализации очереди).
* Этап «Главы» в native: `skipped` + detail. Тексты ошибок — ключи `epub.issue.*`, `epub.native.*` в `core/i18n.py` и `locales/{ru,en}.js`.

## 6. Тесты (`tests/test_epub_native.py`, `tests/test_epub_native_pipeline.py`)
архив/mimetype/ресурсы/CRC; container без учёта регистра; zip-slip; битый OPF/spine; DRM vs обфускация шрифтов;
токенизатор (сущности, пробелы, `<br/>`, сноски, комментарии); `plan_patch` (в слоте, на стыке, в ссылке);
`tag_skeleton` до/после; патч OPF (плейсхолдеры, нет элемента, creators); склейка; Resume (режим + sig);
библиотека (`pipeline_mode`, статус сохранения); e2e через `process_file`.

## 7. Актуальные дополнения реализации (v2.15.5)

- **Атомарная запись и `.draft.fb2` (`output.py`, `state.py`, `library.py`):** `save_projection` проверяет записанный XML и подпись `ATTR_SIG` чтением обратно перед `os.replace`; `write_native_book` сначала пишет черновик `work/<id>.draft.fb2`, заменяет целевой EPUB и только затем переносит черновик в подтверждённый `work/<id>.fb2`, что позволяет безопасно повторять сохранение (`Retry`) и восстанавливаться после сбоя/перезапуска без повторного ИИ.
- **Безопасность архивов и пути Windows (`archive.py`, `_staging.py`, `fb2.py`):** общий `check_epub_drm` и `check_archive_size` вызываются до чтения глав в обоих режимах (включая fallback-конвертер), добавлены `safe_xml_parser()`, защита от коллизий регистра, немаркированный UTF-8 в ZIP и `win_long_path` (`\\?\...`) для путей >240 символов.
- **Метаданные OPF (`opf.py`, `projection.py`, `fb2_meta.py`):** синхронная правка и удаление смешанных схем серий (`calibre:series` + EPUB3 `belongs-to-collection`) с сохранением чужих коллекций, поддержка псевдонимов (`file-as`, `<nickname>`) и дробных номеров (`2,5`).
- **Пропущенные правки и Undo (`engine.py`, `state.py`, `review.js`, `routes.py`):** карточки привязаны к `n:ref` / `n:merged_refs`; непереносимые правки не помечаются принятыми, показывают локализованную причину пропуска и при ручной правке могут быть точечно сброшены через `POST /api/items/<id>/revert-unmappable`; Undo поддерживается для одиночных и массовых решений.
- **Раздельные чекпоинты (`checkpoints.py`, `engine.py`):** снимки `native_epub` и `fb2_pipeline` хранятся под раздельными ключами с безопасной миграцией старых нативных снимков и независимой очисткой при `restart` / сохранении.
