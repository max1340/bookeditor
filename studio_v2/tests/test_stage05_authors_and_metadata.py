# -*- coding: utf-8 -*-
"""Этап 05: регрессионные тесты авторов, file-as, автонормализации, цепочек unmerge,
повторной AI-проверки, гонок паспорта/обработки и сбоя конвертации при откате.

Только синтетические книги во временных папках; без сети, реальных книг и ключей.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import zipfile
from pathlib import Path
from unittest import mock

import pytest
from lxml import etree

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import author_merge  # noqa: E402
from app.core.formats import output as fmt_output  # noqa: E402
from app.core.formats import registry as fmt_registry  # noqa: E402
from app.core.formats.epub_native import EpubArchive, NativeEpubDocument, parse_opf  # noqa: E402
from app.core.formats.epub_native.projection import opf_meta_view  # noqa: E402
from app.server.state import StudioService  # noqa: E402

FB2_NS = "http://www.gribuser.ru/xml/fictionbook/2.0"


def _fb2_bytes(
    title: str,
    first: str,
    last: str,
    *,
    middle: str = "",
    series: str = "",
    series_no: int | None = None,
    body: str = "Первый абзац синтетической книги для проверки.",
) -> bytes:
    mid = f"<middle-name>{middle}</middle-name>" if middle else ""
    seq = ""
    if series:
        num = f' number="{series_no}"' if series_no else ""
        seq = f'<sequence name="{series}"{num}/>'
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<FictionBook xmlns="{FB2_NS}">'
        "<description><title-info>"
        f"<genre>sf</genre><author><first-name>{first}</first-name>{mid}<last-name>{last}</last-name></author>"
        f"<book-title>{title}</book-title><lang>ru</lang>{seq}"
        "</title-info>"
        "<document-info><author><nickname>synth</nickname></author>"
        "<date>2026-01-01</date><id>synth-id</id><version>1.0</version></document-info>"
        "</description>"
        f"<body><section><title><p>Глава 1</p></title><p>{body}</p></section></body>"
        "</FictionBook>"
    ).encode("utf-8")


def _make_epub(
    path: Path,
    *,
    title: str,
    creators_xml: str,
    body: str = "Первый абзац синтетической книги в формате EPUB.",
) -> Path:
    container = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        "</container>"
    )
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="bookid" version="2.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">\n'
        f"  <dc:title>{title}</dc:title>\n"
        f"  {creators_xml}\n"
        "  <dc:language>ru</dc:language>\n"
        '  <dc:identifier id="bookid">urn:uuid:synth-epub-1</dc:identifier>\n'
        "</metadata>"
        "<manifest>"
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        "</manifest>"
        '<spine><itemref idref="ch1"/></spine>'
        "</package>"
    )
    xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Глава 1</title></head>'
        f"<body><p>{body}</p></body></html>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/ch1.xhtml", xhtml)
    return path


def _make_service(tmp_path: Path, **extra_settings) -> tuple[StudioService, Path]:
    out_root = tmp_path / "LibraryBooks"
    out_root.mkdir(parents=True, exist_ok=True)
    svc = StudioService(
        config_path=tmp_path / "settings.json",
        library_data_dir=tmp_path / "appdata_lib",
    )
    settings = {
        "library_dir": str(out_root),
        "save_mode": "library",
        "metadata_review_on_save": "off",
        "auto_audit_queue_metadata": False,
        **extra_settings,
    }
    svc.save_settings(settings)
    return svc, out_root


def _process_and_wait(svc: StudioService, src: Path, *, save_mode: str = "library") -> tuple[str, dict]:
    added = svc.add_paths([str(src)], source="picker")
    assert added["ok"] and added["added_ids"], added
    iid = added["added_ids"][0]
    res = svc.start_processing({"use_ai": False, "save_mode": save_mode, "item_id": iid})
    assert res["ok"], res
    deadline = time.time() + 60
    while svc._running and time.time() < deadline:
        time.sleep(0.02)
    assert not svc._running
    item = svc._items_by_id[iid]
    assert item["status"] == "done", item
    return iid, item


def _seed_finalized_fb2(
    svc: StudioService,
    out_root: Path,
    tmp_path: Path,
    *,
    eid: str,
    title: str,
    first: str,
    last: str,
    series: str = "",
    series_no: int | None = None,
    verified: bool = False,
) -> tuple[Path, Path]:
    author = f"{first} {last}".strip()
    book_dir = out_root / author / title
    book_dir.mkdir(parents=True, exist_ok=True)
    out_p = book_dir / f"{title}_fixed.fb2"
    src_p = tmp_path / f"{eid}.fb2"
    raw = _fb2_bytes(title, first, last, series=series, series_no=series_no)
    out_p.write_bytes(raw)
    src_p.write_bytes(raw)
    xml_txt = raw.decode("utf-8")
    svc._library.upsert_entry(
        {
            "id": eid,
            "title": title,
            "author": author,
            "series": series,
            "series_no": series_no,
            "status": "done",
            "finalized": True,
            "save_mode": "library",
            "out_format": "fb2",
            "metadata_verified": verified,
            "source_path": str(src_p),
            "book_dir": str(book_dir),
            "output_path": str(out_p),
        },
        session_payload={
            "editor_xml": xml_txt,
            "baseline_editor_xml": xml_txt,
            "edits": [],
            "stats": {"fixed_path": str(out_p), "book_dir": str(book_dir)},
        },
    )
    return out_p, book_dir


def _fb2_author(path: Path) -> str:
    root = etree.fromstring(path.read_bytes())
    parts = [
        (root.findtext(f".//{{{FB2_NS}}}title-info/{{{FB2_NS}}}author/{{{FB2_NS}}}{tag}") or "").strip()
        for tag in ("first-name", "middle-name", "last-name")
    ]
    return " ".join(p for p in parts if p)


def _fb2_title(path: Path) -> str:
    root = etree.fromstring(path.read_bytes())
    return (root.findtext(f".//{{{FB2_NS}}}title-info/{{{FB2_NS}}}book-title") or "").strip()


def _opf_creators_and_title(epub_path: Path) -> tuple[str, list[tuple[str, str]]]:
    with EpubArchive.open(epub_path) as arch:
        md = parse_opf(arch).metadata
    return md.title, [(c.text, c.file_as) for c in md.creators]


# ---------------------------------------------------------------------------
# 1. Потеря автора из-за opf:file-as="Неизвестный" (Haui_Pesok / garri*)
# ---------------------------------------------------------------------------


def test_epub_placeholder_file_as_does_not_overwrite_real_creator(tmp_path):
    haui = _make_epub(
        tmp_path / "Haui_Pesok.epub",
        title="Песок",
        creators_xml='<dc:creator opf:file-as="Неизвестный">Хью Хауи</dc:creator>',
    )
    garri = _make_epub(
        tmp_path / "garri_potter.epub",
        title="Гарри Поттер и философский камень",
        creators_xml='<dc:creator opf:file-as="Неизвестный">Джоан К. Роулинг</dc:creator>',
    )

    # Проекция и opf_meta_view сохраняют настоящего автора
    with EpubArchive.open(haui) as arch:
        assert opf_meta_view(parse_opf(arch))["authors"] == ["Хью Хауи"]
    doc_h = NativeEpubDocument.load(haui)
    assert doc_h.metadata()["first_name"] == "Хью"
    assert doc_h.metadata()["last_name"] == "Хауи"

    with EpubArchive.open(garri) as arch:
        assert opf_meta_view(parse_opf(arch))["authors"] == ["Джоан К. Роулинг"]
    doc_g = NativeEpubDocument.load(garri)
    assert doc_g.metadata()["first_name"] == "Джоан К."
    assert doc_g.metadata()["last_name"] == "Роулинг"

    # Полный цикл сервиса: добавление -> загрузка/просмотр -> обработка -> финализация -> правка OPF
    svc, out_root = _make_service(tmp_path, epub_native=True, output_format="epub")
    try:
        for src, expected_probe_author, expected_folder_author in (
            (haui, "Хью Хауи", "Хью Хауи"),
            (garri, "Джоан К. Роулинг", "Джоан Роулинг"),
        ):
            added = svc.add_paths([str(src)], source="picker")
            assert added["ok"], added
            iid = added["added_ids"][0]
            assert svc._items_by_id[iid]["book_author"] == expected_probe_author

            # _ensure_item_loaded / _extract_light_meta_and_thumb не затирают автора
            svc._ensure_item_loaded(svc._items_by_id[iid])
            assert svc._items_by_id[iid]["book_author"] == expected_probe_author

            res = svc.start_processing({"use_ai": False, "save_mode": "library", "item_id": iid})
            assert res["ok"], res
            deadline = time.time() + 60
            while svc._running and time.time() < deadline:
                time.sleep(0.02)
            assert not svc._running
            fin = svc.finalize_item(iid)
            assert fin["ok"], fin
            eid = svc._items_by_id[iid]["library_id"]
            entry = svc._library.get_entry(eid)
            assert entry["author"] != ""
            assert "Неизвестн" not in entry["author"]
            assert expected_folder_author in entry["book_dir"]
            assert "Без автора" not in entry["book_dir"]
            assert Path(entry["output_path"]).is_file()

            sess = svc._library.load_session(eid)
            assert sess and "Неизвестный" not in sess["editor_xml"]
            assert "Хауи" in sess["editor_xml"] or "Роулинг" in sess["editor_xml"]

        # Правка автора обновляет слот 0 в OPF (не создаёт дублирующий dc:creator) и чинит file-as
        haui_eid = next(e["id"] for e in svc._library.list_entries() if e["title"] == "Песок")
        ed = svc.edit_library_book_metadata(haui_eid, {"title": "Песок", "author": "Хью Хауи-Тест"})
        assert ed["ok"] and ed["file_written"], ed
        entry_after = svc._library.get_entry(haui_eid)
        _t, creators = _opf_creators_and_title(Path(entry_after["output_path"]))
        assert len(creators) == 1
        assert creators[0][0] == "Хью Хауи-Тест"
        assert "Неизвестный" not in creators[0][1]
    finally:
        svc.flush_background_writes()


def test_epub_creator_edge_cases_and_non_native_conversion(tmp_path):
    # 1. dc:creator = "Неизвестный", но file-as валидный -> берём file-as
    ep1 = _make_epub(
        tmp_path / "fallback_file_as.epub",
        title="Книга 1",
        creators_xml='<dc:creator opf:file-as="Хауи, Хью">Неизвестный</dc:creator>',
    )
    with EpubArchive.open(ep1) as arch:
        assert opf_meta_view(parse_opf(arch))["authors"] == ["Хью Хауи"]

    # 2. Первый creator пустой/заглушка, второй настоящий -> берём второго
    ep2 = _make_epub(
        tmp_path / "second_creator.epub",
        title="Книга 2",
        creators_xml=(
            '<dc:creator opf:file-as="Неизвестный">Неизвестный</dc:creator>'
            '<dc:creator opf:file-as="Unknown">Хью Хауи</dc:creator>'
        ),
    )
    with EpubArchive.open(ep2) as arch:
        assert opf_meta_view(parse_opf(arch))["authors"] == ["Хью Хауи"]

    # 3. Ненативный EPUB → FB2 также сохраняет автора при file-as="Неизвестный"
    from app.core.formats.fb2 import FB2Document

    xml_text, _enc = FB2Document.load(ep2).xml_with_encoding()
    root = etree.fromstring(xml_text.encode("utf-8"))
    assert root.findtext(f".//{{{FB2_NS}}}title-info/{{{FB2_NS}}}author/{{{FB2_NS}}}first-name") == "Хью"
    assert root.findtext(f".//{{{FB2_NS}}}title-info/{{{FB2_NS}}}author/{{{FB2_NS}}}last-name") == "Хауи"


# ---------------------------------------------------------------------------
# 2. Автонормализация не сливает нечёткие совпадения (Алина и Арина Ивановы)
# ---------------------------------------------------------------------------


def test_auto_normalize_never_merges_fuzzy_alina_arina_and_never_marks_verified(tmp_path):
    svc, out_root = _make_service(tmp_path, auto_normalize_authors=False)
    try:
        p_alina, d_alina = _seed_finalized_fb2(
            svc, out_root, tmp_path, eid="alina1", title="Север", first="Алина", last="Иванова", verified=False
        )
        p_arina, d_arina = _seed_finalized_fb2(
            svc, out_root, tmp_path, eid="arina1", title="Юг", first="Арина", last="Иванова", verified=False
        )
        # Неоднозначный инициал «Иванова А.» подходит к обеим — тоже не должен автосливаться.
        p_init, d_init = _seed_finalized_fb2(
            svc, out_root, tmp_path, eid="init1", title="Восток", first="А.", last="Иванова", verified=False
        )
        # Однозначная пара с инициалами («Николай Грошев» и «Грошев Н.»)
        _seed_finalized_fb2(
            svc, out_root, tmp_path, eid="gr1", title="Зона", first="Николай", last="Грошев", verified=False
        )
        _seed_finalized_fb2(
            svc, out_root, tmp_path, eid="gr2", title="Вектор", first="Н.", last="Грошев", verified=False
        )

        # В подсказках Алина/Арина отмечены как fuzzy=True (только предлагать)
        sugs = svc.get_author_overview()["authors"]["suggestions"]
        aa = [s for s in sugs if {s["source"], s["into"]} == {"Алина Иванова", "Арина Иванова"}]
        assert len(aa) == 1 and aa[0]["fuzzy"] is True

        # Включаем автонормализацию
        svc.save_settings({"auto_normalize_authors": True})

        # Алина и Арина НЕ слиты, папки/файлы/индекс/сессии целы, verified остаётся False
        e_alina = svc._library.get_entry("alina1")
        e_arina = svc._library.get_entry("arina1")
        e_init = svc._library.get_entry("init1")
        assert e_alina["author"] == "Алина Иванова"
        assert e_arina["author"] == "Арина Иванова"
        assert e_init["author"] == "А. Иванова"
        assert e_alina["metadata_verified"] is False
        assert e_arina["metadata_verified"] is False
        assert p_alina.is_file() and _fb2_author(p_alina) == "Алина Иванова"
        assert p_arina.is_file() and _fb2_author(p_arina) == "Арина Иванова"
        assert d_alina.is_dir() and d_arina.is_dir() and d_init.is_dir()
        assert "Алина" in svc._library.load_session("alina1")["editor_xml"]
        assert "Арина" in svc._library.load_session("arina1")["editor_xml"]

        # Однозначный дубль с инициалами (Грошев Н. → Николай Грошев) слился, но НЕ стал verified=True
        e_gr2 = svc._library.get_entry("gr2")
        assert e_gr2["author"] == "Николай Грошев"
        assert e_gr2["metadata_verified"] is False
        assert _fb2_author(Path(e_gr2["output_path"])) == "Николай Грошев"
    finally:
        svc.flush_background_writes()


# ---------------------------------------------------------------------------
# 3. Цепочка A→B→C, сохранение истории ошибок/пропусков, отменённые подсказки (:4702)
# ---------------------------------------------------------------------------


def test_unmerge_chain_a_b_c_restores_disk_folder_index_session_and_prunes_downstream(tmp_path):
    svc, out_root = _make_service(tmp_path)
    try:
        _seed_finalized_fb2(svc, out_root, tmp_path, eid="book_a", title="Том А", first="А.", last="Автор", verified=False)
        _seed_finalized_fb2(svc, out_root, tmp_path, eid="book_b", title="Том Б", first="Алексей", last="Автор", verified=False)
        _seed_finalized_fb2(svc, out_root, tmp_path, eid="book_c", title="Том В", first="Алексей", last="Авторов", verified=True)

        # A → B → C
        m1 = svc.merge_authors(["А. Автор"], "Алексей Автор")
        assert m1["ok"] and m1["updated_books"] == 1, m1
        m2 = svc.merge_authors(["Алексей Автор"], "Алексей Авторов")
        assert m2["ok"] and m2["updated_books"] == 2, m2
        assert svc._library.get_entry("book_a")["author"] == "Алексей Авторов"
        assert svc._library.get_entry("book_b")["author"] == "Алексей Авторов"

        # Отмена A: book_a реально возвращается к «А. Автор», book_b остаётся у C
        un_a = svc.unmerge_author("А. Автор")
        assert un_a["ok"] and un_a["restored_books"] == 1, un_a
        ea = svc._library.get_entry("book_a")
        eb = svc._library.get_entry("book_b")
        assert ea["author"] == "А. Автор"
        assert ea["metadata_verified"] is False
        assert "А. Автор" in ea["book_dir"]
        assert _fb2_author(Path(ea["output_path"])) == "А. Автор"
        assert "А." in svc._library.load_session("book_a")["editor_xml"]
        assert eb["author"] == "Алексей Авторов"
        assert "Алексей Авторов" in eb["book_dir"]
        assert _fb2_author(Path(eb["output_path"])) == "Алексей Авторов"

        # История для B→C сохранила book_b (book_a очищен), повторная отмена B возвращает book_b
        batches = svc._library.author_aliases.batches()
        assert len(batches) == 1
        assert [bk["entry_id"] for bk in batches[0]["books"]] == ["book_b"]
        un_b = svc.unmerge_author("Алексей Автор")
        assert un_b["ok"] and un_b["restored_books"] == 1, un_b
        eb_back = svc._library.get_entry("book_b")
        assert eb_back["author"] == "Алексей Автор"
        assert "Алексей Автор" in eb_back["book_dir"]
        assert _fb2_author(Path(eb_back["output_path"])) == "Алексей Автор"
        assert svc._library.author_aliases.batches() == []
        assert svc._library.author_aliases.aliases() == {}
    finally:
        svc.flush_background_writes()


def test_unmerge_preserves_history_and_alias_on_error_and_processing_skip(tmp_path):
    svc, out_root = _make_service(tmp_path)
    try:
        _seed_finalized_fb2(svc, out_root, tmp_path, eid="b1", title="Книга 1", first="Джоанн", last="Роулинг")
        _seed_finalized_fb2(svc, out_root, tmp_path, eid="b0", title="Книга 0", first="Джоан", last="Роулинг")
        assert svc.merge_authors(["Джоанн Роулинг"], "Джоан Роулинг")["ok"]

        # 1. Ошибка при откате: история и правило сохраняются, возвращается ok=False
        with mock.patch.object(svc, "_apply_book_metadata_locked", return_value={"id": "b1", "ok": False, "message": "disk io fail"}):
            fail_res = svc.unmerge_author("Джоанн Роулинг")
        assert fail_res["ok"] is False
        assert fail_res["restored_books"] == 0
        assert len(fail_res["failed"]) == 1
        assert len(svc._library.author_aliases.batches()) == 1
        assert svc._library.author_aliases.aliases()

        # 2. Пропуск из-за обработки: история и правило сохраняются
        with mock.patch.object(svc, "_entry_is_processing", return_value=True):
            skip_res = svc.unmerge_author("Джоанн Роулинг")
        assert skip_res["restored_books"] == 0
        assert [x["id"] for x in skip_res["skipped_processing"]] == ["b1"]
        assert len(svc._library.author_aliases.batches()) == 1
        assert svc._library.author_aliases.aliases()

        # 3. После устранения проблемы повторный unmerge успешно откатывает книгу
        ok_res = svc.unmerge_author("Джоанн Роулинг")
        assert ok_res["ok"] and ok_res["restored_books"] == 1
        e1 = svc._library.get_entry("b1")
        assert e1["author"] == "Джоанн Роулинг"
        assert _fb2_author(Path(e1["output_path"])) == "Джоанн Роулинг"
        assert svc._library.author_aliases.batches() == []
        assert svc._library.author_aliases.aliases() == {}
    finally:
        svc.flush_background_writes()


def test_cancelled_alias_and_dismissed_suggestion_not_applied_after_run(tmp_path):
    svc, out_root = _make_service(tmp_path)
    try:
        # Создаём правило слияния, затем добавляем новую книгу в очередь (получает _alias_author_target)
        svc._library.author_aliases.merge(["Джоанн Роулинг"], "Джоан Роулинг")
        fb2 = tmp_path / "cup.fb2"
        fb2.write_bytes(_fb2_bytes("Кубок огня", "Джоанн", "Роулинг"))
        added = svc.add_paths([str(fb2)], source="picker")
        iid = added["added_ids"][0]
        assert svc._items_by_id[iid].get("_alias_author_target") == "Джоан Роулинг"

        # До завершения обработки пользователь отменяет объединение
        svc.unmerge_author("Джоан Роулинг")
        assert "_alias_author_target" not in svc._items_by_id[iid]
        assert svc._items_by_id[iid]["book_author"] == "Джоанн Роулинг"

        # Даже если подсказка осталась на элементе (гонка), _apply_author_alias_after_run проверяет актуальные правила
        svc._items_by_id[iid]["_alias_author_target"] = "Джоан Роулинг"
        svc._items_by_id[iid]["_alias_author_source"] = "Джоанн Роулинг"
        _seed_finalized_fb2(svc, out_root, tmp_path, eid="cup_id", title="Кубок огня", first="Джоанн", last="Роулинг")
        svc._items_by_id[iid]["library_id"] = "cup_id"
        assert svc._apply_author_alias_after_run(svc._items_by_id[iid]) is False
        assert svc._library.get_entry("cup_id")["author"] == "Джоанн Роулинг"

        # Отклонённая подсказка («Это разные люди») также блокирует применение
        svc._library.author_aliases.merge(["Джоанн Роулинг"], "Джоан Роулинг")
        svc.dismiss_author_suggestion("Джоанн Роулинг", "Джоан Роулинг")
        svc._items_by_id[iid]["_alias_author_target"] = "Джоан Роулинг"
        svc._items_by_id[iid]["_alias_author_source"] = "Джоанн Роулинг"
        assert svc._apply_author_alias_after_run(svc._items_by_id[iid]) is False
        assert svc._library.get_entry("cup_id")["author"] == "Джоанн Роулинг"
    finally:
        svc.flush_background_writes()


# ---------------------------------------------------------------------------
# 4. Зависание повторной AI-проверки авторов и устаревший AI-кэш
# ---------------------------------------------------------------------------


def test_repeated_author_ai_check_does_not_deadlock_and_invalidates_stale_cache(tmp_path):
    svc, _out_root = _make_service(tmp_path)
    try:
        svc._library.upsert_entry({"id": "a1", "title": "Оно", "author": "Стивен Кинг", "status": "done"})
        svc._library.upsert_entry({"id": "a2", "title": "It", "author": "Stephen King", "status": "done"})

        started = threading.Event()
        release = threading.Event()
        calls = {"n": 0}
        fail_flag = {"fail": False}

        class BlockingEngine:
            def __init__(self, *a, **kw):
                self._usage_sink = None

            def reset_usage_tracking(self, *a, **kw):
                pass

            def make_client(self, *a, **kw):
                return object()

            def compare_authors(self, client, model, *, items, fast_no_think=True):
                calls["n"] += 1
                started.set()
                release.wait(timeout=5.0)
                if fail_flag["fail"]:
                    raise RuntimeError("upstream_503")
                ids = {it["name"]: it["id"] for it in items}
                return {"groups": [{"ids": [ids["Стивен Кинг"], ids["Stephen King"]], "confidence": 0.95, "reason": "ok"}]}

            def _close_active_http_client(self):
                pass

        ai_cfg = {
            "provider_id": "openai", "model": "model-a", "base_url": "http://127.0.0.1:1",
            "api_key": "k", "timeout": 5.0, "pricing": {}, "fast_no_think": True,
        }
        svc.save_settings({"model": "model-a"})

        with mock.patch("app.server.state.bc.FB2RepairEngineV2", BlockingEngine), \
             mock.patch.object(svc, "_meta_ai_settings", return_value=ai_cfg):
            r1 = svc.start_author_ai_check()
            assert r1["ok"] and r1["author_ai"]["running"] is True
            assert started.wait(timeout=3.0)

            # Повторный вызов пока проверка идёт НЕ зависает (ранее был deadlock на threading.Lock)
            holder: dict = {}
            t = threading.Thread(target=lambda: holder.setdefault("res", svc.start_author_ai_check()))
            t.start()
            t.join(timeout=3.0)
            assert not t.is_alive(), "Deadlock on repeated start_author_ai_check!"
            assert holder["res"]["ok"] is True
            assert holder["res"]["author_ai"]["running"] is True

            release.set()
            for _ in range(100):
                snap = svc.get_author_overview()
                if not snap["author_ai"]["running"]:
                    break
                time.sleep(0.02)
            assert snap["author_ai"]["checked"] is True
            assert calls["n"] == 1

            # 1. Смена модели делает кэш (в памяти и на диске) устаревшим
            svc.save_settings({"model": "model-b"})
            snap_m2 = svc.get_author_overview()
            assert snap_m2["author_ai"]["checked"] is False
            assert snap_m2["author_ai"]["suggestions"] == []

            # 2. Устаревший по времени (TTL) кэш на диске не используется
            svc.save_settings({"model": "model-a"})
            raw_cache = json.loads(svc._library.author_ai_cache.path.read_text(encoding="utf-8"))
            raw_cache["checked_at"] = int(time.time() * 1000) - (author_merge.AI_CACHE_TTL_SEC + 60) * 1000
            svc._library.author_ai_cache.path.write_text(json.dumps(raw_cache), encoding="utf-8")
            with svc._author_ai_lock:
                svc._author_ai.update({"checked": False, "groups": [], "checked_names": set()})
            snap_old = svc.get_author_overview()
            assert snap_old["author_ai"]["checked"] is False

            # 3. При повторном запуске, завершившемся ошибкой, старый кэш не «воскресает» поверх ошибки
            svc._library.author_ai_cache.save(
                author_merge.author_names_hash(["Стивен Кинг", "Stephen King"]),
                [{"names": ["Стивен Кинг", "Stephen King"], "confidence": 0.9, "reason": "old"}],
                model="model-a",
            )
            fail_flag["fail"] = True
            started.clear()
            release.set()
            r_err = svc.start_author_ai_check()
            assert r_err["ok"]
            for _ in range(100):
                snap_err = svc.get_author_overview()
                if not snap_err["author_ai"]["running"]:
                    break
                time.sleep(0.02)
            assert snap_err["author_ai"]["checked"] is False
            assert "upstream_503" in snap_err["author_ai"]["error"]
            assert snap_err["author_ai"]["suggestions"] == []
    finally:
        svc.flush_background_writes()


# ---------------------------------------------------------------------------
# 5. Перечитывание паспорта под _book_save_lock и согласование со стартом обработки
# ---------------------------------------------------------------------------


def test_merge_and_unmerge_reload_passport_under_lock_without_clobbering_edits(tmp_path):
    svc, out_root = _make_service(tmp_path)
    try:
        _seed_finalized_fb2(svc, out_root, tmp_path, eid="m1", title="Старое имя", first="Джоанн", last="Роулинг")
        _seed_finalized_fb2(svc, out_root, tmp_path, eid="m0", title="База", first="Джоан", last="Роулинг")

        # Удерживаем _book_save_lock: запускаем merge_authors в фоне, затем меняем название и серию под тем же lock
        merge_res: dict = {}
        with svc._book_save_lock:
            t = threading.Thread(target=lambda: merge_res.setdefault("r", svc.merge_authors(["Джоанн Роулинг"], "Джоан Роулинг")))
            t.start()
            time.sleep(0.08)
            ed = svc.edit_library_book_metadata(
                "m1", {"title": "Новое имя", "author": "Джоанн Роулинг", "series": "Поттериана", "series_no": 3}
            )
            assert ed["ok"], ed
        t.join(timeout=10.0)
        assert not t.is_alive() and merge_res["r"]["ok"]

        e_after_merge = svc._library.get_entry("m1")
        assert e_after_merge["author"] == "Джоан Роулинг"
        assert e_after_merge["title"] == "Новое имя"
        assert e_after_merge["series"] == "Поттериана"
        assert e_after_merge["series_no"] == 3
        assert _fb2_title(Path(e_after_merge["output_path"])) == "Новое имя"
        assert "Новое имя" in svc._library.load_session("m1")["editor_xml"]

        # То же для unmerge_author: параллельная правка названия/серии не затирается при откате
        unmerge_res: dict = {}
        with svc._book_save_lock:
            t2 = threading.Thread(target=lambda: unmerge_res.setdefault("r", svc.unmerge_author("Джоан Роулинг")))
            t2.start()
            time.sleep(0.08)
            ed2 = svc.edit_library_book_metadata(
                "m1", {"title": "Финальное имя", "author": "Джоан Роулинг", "series": "Поттериана", "series_no": 4}
            )
            assert ed2["ok"], ed2
        t2.join(timeout=10.0)
        assert not t2.is_alive() and unmerge_res["r"]["ok"]

        e_after_unmerge = svc._library.get_entry("m1")
        assert e_after_unmerge["author"] == "Джоанн Роулинг"
        assert e_after_unmerge["title"] == "Финальное имя"
        assert e_after_unmerge["series"] == "Поттериана"
        assert e_after_unmerge["series_no"] == 4
        assert _fb2_title(Path(e_after_unmerge["output_path"])) == "Финальное имя"
        assert "Финальное имя" in svc._library.load_session("m1")["editor_xml"]
    finally:
        svc.flush_background_writes()


def test_start_processing_serialized_with_book_save_lock(tmp_path):
    svc, _out_root = _make_service(tmp_path)
    try:
        src = tmp_path / "race.fb2"
        src.write_bytes(_fb2_bytes("Книга гонки", "Джоанн", "Роулинг"))
        added = svc.add_paths([str(src)], source="picker")
        iid = added["added_ids"][0]

        order: list[str] = []
        start_holder: dict = {}

        # Пока _book_save_lock удерживается (идёт запись паспорта), start_processing ждёт его освобождения
        with svc._book_save_lock:
            t = threading.Thread(
                target=lambda: (
                    start_holder.setdefault("r", svc.start_processing({"use_ai": False, "save_mode": "library", "item_id": iid})),
                    order.append("start_returned"),
                )
            )
            t.start()
            time.sleep(0.1)
            assert svc._running is False, "start_processing must wait for _book_save_lock!"
            order.append("lock_released")
        t.join(timeout=10.0)
        assert not t.is_alive()
        assert start_holder["r"]["ok"]
        assert order == ["lock_released", "start_returned"]

        deadline = time.time() + 60
        while svc._running and time.time() < deadline:
            time.sleep(0.02)
        assert not svc._running
        assert svc._items_by_id[iid]["status"] == "done"
    finally:
        svc.flush_background_writes()


# ---------------------------------------------------------------------------
# 6. Отказ конвертации при откате паспорта (revert_metadata_fix :6133–75)
# ---------------------------------------------------------------------------


def test_revert_metadata_fix_conversion_failure_marks_unsaved_and_preserves_consistency(tmp_path):
    svc, out_root = _make_service(tmp_path, output_format="epub", epub_native=False)
    try:
        src = tmp_path / "conv_book.fb2"
        src.write_bytes(_fb2_bytes("Исходное название", "Иван", "Петров"))
        iid, item = _process_and_wait(svc, src, save_mode="library")
        fin = svc.finalize_item(iid)
        assert fin["ok"], fin
        eid = item["library_id"]
        entry0 = svc._library.get_entry(eid)
        assert entry0["out_format"] == "epub"
        assert entry0["pipeline_mode"] == fmt_registry.PIPELINE_FB2

        # Применяем правку паспорта -> пересобирает EPUB и переносит папку
        ed = svc.edit_library_book_metadata(eid, {"title": "Новое название", "author": "Пётр Сидоров"})
        assert ed["ok"] and ed["file_written"], ed
        entry_fixed = svc._library.get_entry(eid)
        epub_fixed = Path(entry_fixed["output_path"])
        work_p = Path(entry_fixed["work_path"])
        assert epub_fixed.is_file() and work_p.is_file()
        assert _opf_creators_and_title(epub_fixed)[0] == "Новое название"
        work_before_revert = work_p.read_bytes()
        epub_before_revert = epub_fixed.read_bytes()

        # Имитируем отказ конвертации при откате паспорта
        fail_res = fmt_output.ExportResult(False, message="convert_boom")
        with mock.patch.object(fmt_output, "convert_file", return_value=fail_res):
            rev = svc.revert_metadata_fix(eid)

        assert rev["ok"] is True
        assert "convert_boom" in rev["message"]

        # Индекс помечен unsaved=True, saved_current=False, паспорт возвращён к исходному
        entry_rev = svc._library.get_entry(eid)
        assert entry_rev["title"] == "Исходное название"
        assert entry_rev["author"] == "Иван Петров"
        assert entry_rev["unsaved"] is True
        assert entry_rev["saved_current"] is False
        assert entry_rev["metadata_verified"] is False

        # Файл на диске и рабочая копия согласованы (откат work к snapshot, EPUB не испорчен)
        epub_after_fail = Path(entry_rev["output_path"])
        assert epub_after_fail.is_file()
        assert epub_after_fail.read_bytes() == epub_before_revert
        assert work_p.read_bytes() == work_before_revert

        # Сессия содержит исходный паспорт и флаг unsaved=True + обновлённый путь
        sess = svc._library.load_session(eid)
        assert sess is not None
        assert sess.get("unsaved") is True
        assert "Исходное название" in sess["editor_xml"]
        assert sess["stats"]["fixed_path"] == str(epub_after_fail)

        # Повторное открытие из библиотеки и обычное «Сохранить» дописывает откат в EPUB и снимает unsaved
        svc.remove_item(iid)
        opened = svc.open_from_library(eid)
        assert opened["ok"], opened
        new_id = opened["active_id"]
        assert svc._items_by_id[new_id]["_unsaved"] is True
        assert "Исходное название" in svc._items_by_id[new_id]["editor_xml"]

        saved = svc.save_item_edits(new_id, None, "library")
        assert saved["ok"], saved
        entry_final = svc._library.get_entry(eid)
        assert entry_final["unsaved"] is False
        assert entry_final["saved_current"] is True
        assert _opf_creators_and_title(Path(entry_final["output_path"]))[0] == "Исходное название"
        assert _fb2_title(work_p) == "Исходное название"
    finally:
        svc.flush_background_writes()


# ---------------------------------------------------------------------------
# 7. Реальные копии Haui_Pesok.epub и garri*.epub, цепочка A→B→C (B и сбой C),
#    инвалидация AI-кэша при <2 авторах / clear_library, откат 3-словного автора
# ---------------------------------------------------------------------------


def test_real_epub_copies_preserve_author_with_placeholder_file_as(tmp_path):
    import hashlib
    import shutil

    rt_dir = STUDIO_DIR.parent / "real_textbooks"
    haui_src = rt_dir / "Haui_Pesok.epub"
    garri_cands = sorted(rt_dir.glob("garri*.epub"))
    if not haui_src.is_file() or not garri_cands:
        pytest.skip("real_textbooks copies not present")
    garri_src = garri_cands[0]

    def _sha256(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()

    orig_hashes = {haui_src: _sha256(haui_src), garri_src: _sha256(garri_src)}
    books_dir = tmp_path / "copies"
    books_dir.mkdir(parents=True, exist_ok=True)
    haui_copy = books_dir / haui_src.name
    garri_copy = books_dir / garri_src.name
    shutil.copy2(haui_src, haui_copy)
    shutil.copy2(garri_src, garri_copy)

    svc, _out_root = _make_service(tmp_path, epub_native=True, output_format="epub")
    try:
        cases = (
            (haui_copy, "Хью Хауи"),
            (garri_copy, "Джоанн Кэтлин Роулинг"),
        )
        for src, expected_author in cases:
            added = svc.add_paths([str(src)], source="picker")
            assert added["ok"] and added["added_ids"], added
            iid = added["added_ids"][0]
            it = svc._items_by_id[iid]
            assert it["book_author"] == expected_author

            svc._ensure_item_loaded(it)
            assert it["book_author"] == expected_author

            res = svc.start_processing({"use_ai": False, "save_mode": "library", "item_id": iid})
            assert res["ok"], res
            deadline = time.time() + 60
            while svc._running and time.time() < deadline:
                time.sleep(0.02)
            assert not svc._running
            assert it["status"] == "done", it

            fin = svc.finalize_item(iid)
            assert fin["ok"], fin
            eid = it["library_id"]
            entry = svc._library.get_entry(eid)
            assert entry["author"] == expected_author
            assert "Неизвестн" not in entry["author"]
            assert "Без автора" not in entry["book_dir"]
            assert "Неизвестн" not in entry["book_dir"]

            sess = svc._library.load_session(eid)
            assert sess and "Неизвестный" not in sess["editor_xml"]
            _t, creators = _opf_creators_and_title(Path(entry["output_path"]))
            assert creators and creators[0][0] == expected_author
    finally:
        svc.flush_background_writes()
        for orig_p, expected_sha in orig_hashes.items():
            assert _sha256(orig_p) == expected_sha


def test_unmerge_chain_a_b_c_unmerge_b_repoints_a_and_unmerge_c_no_duplicate_on_failure(tmp_path):
    # Сценарий 1: A→B→C, затем unmerge_author("B") перенаправляет A→B
    svc1, out1 = _make_service(tmp_path / "s1")
    try:
        _seed_finalized_fb2(svc1, out1, tmp_path / "s1", eid="ba", title="Том А", first="А.", last="Автор")
        _seed_finalized_fb2(svc1, out1, tmp_path / "s1", eid="bb", title="Том Б", first="Алексей", last="Автор")
        _seed_finalized_fb2(svc1, out1, tmp_path / "s1", eid="bc", title="Том В", first="Алексей", last="Авторов")

        assert svc1.merge_authors(["А. Автор"], "Алексей Автор")["ok"]
        assert svc1.merge_authors(["Алексей Автор"], "Алексей Авторов")["ok"]

        un_b = svc1.unmerge_author("Алексей Автор")
        assert un_b["ok"] and un_b["restored_books"] == 2, un_b
        assert svc1._library.get_entry("ba")["author"] == "Алексей Автор"
        assert svc1._library.get_entry("bb")["author"] == "Алексей Автор"

        aliases_after_b = svc1._library.author_aliases.aliases()
        assert aliases_after_b.get(author_merge.alias_key("А. Автор")) == "Алексей Автор"
        assert len(svc1._library.author_aliases.batches()) == 1

        un_a = svc1.unmerge_author("А. Автор")
        assert un_a["ok"] and un_a["restored_books"] == 1, un_a
        assert svc1._library.get_entry("ba")["author"] == "А. Автор"
        assert svc1._library.author_aliases.aliases() == {}
        assert svc1._library.author_aliases.batches() == []
    finally:
        svc1.flush_background_writes()

    # Сценарий 2: A→B→C, затем unmerge_author("C") при processing для book_a (без дубля и с сохранением истории)
    svc2, out2 = _make_service(tmp_path / "s2")
    try:
        _seed_finalized_fb2(svc2, out2, tmp_path / "s2", eid="ba2", title="Том А2", first="А.", last="Автор")
        _seed_finalized_fb2(svc2, out2, tmp_path / "s2", eid="bb2", title="Том Б2", first="Алексей", last="Автор")
        _seed_finalized_fb2(svc2, out2, tmp_path / "s2", eid="bc2", title="Том В2", first="Алексей", last="Авторов")

        assert svc2.merge_authors(["А. Автор"], "Алексей Автор")["ok"]
        assert svc2.merge_authors(["Алексей Автор"], "Алексей Авторов")["ok"]

        with mock.patch.object(svc2, "_entry_is_processing", side_effect=lambda eid, e=None: eid == "ba2"):
            res = svc2.unmerge_author("Алексей Авторов")
        assert res["ok"] is True
        assert res["restored_books"] == 1
        assert [x["id"] for x in res["skipped_processing"]] == ["ba2"]
        assert svc2._library.get_entry("bb2")["author"] == "Алексей Автор"
        assert svc2._library.get_entry("ba2")["author"] == "Алексей Авторов"

        batches_left = svc2._library.author_aliases.batches()
        ba2_batches = [b for b in batches_left if any(bk["entry_id"] == "ba2" for bk in b["books"])]
        assert len(ba2_batches) == 2

        res2 = svc2.unmerge_author("Алексей Авторов")
        assert res2["ok"] is True and res2["restored_books"] == 1, res2
        assert svc2._library.get_entry("ba2")["author"] == "А. Автор"
        assert svc2._library.author_aliases.batches() == []
    finally:
        svc2.flush_background_writes()


def test_author_ai_cache_invalidates_on_clear_library_and_less_than_two_authors(tmp_path):
    svc, _out_root = _make_service(tmp_path)
    try:
        svc._library.upsert_entry({"id": "c1", "title": "Оно", "author": "Стивен Кинг", "status": "done"})
        svc._library.upsert_entry({"id": "c2", "title": "It", "author": "Stephen King", "status": "done"})
        h = author_merge.author_names_hash(["Стивен Кинг", "Stephen King"])
        svc._library.author_ai_cache.save(
            h,
            [{"names": ["Стивен Кинг", "Stephen King"], "confidence": 0.95, "reason": "ok"}],
            model="model-a",
        )
        svc.save_settings({"model": "model-a"})

        ov = svc.get_author_overview()
        assert ov["author_ai"]["checked"] is True

        # Удаляем одного автора (<2 авторов) — кэш не считается актуальным
        svc.remove_library_entry("c2")
        ov_one = svc.get_author_overview()
        assert ov_one["author_ai"]["checked"] is False
        assert ov_one["author_ai"]["suggestions"] == []

        # Возвращаем второго автора и чистим библиотеку — сбрасывается и in-memory, и файл кэша
        svc._library.upsert_entry({"id": "c2", "title": "It", "author": "Stephen King", "status": "done"})
        assert svc.get_author_overview()["author_ai"]["checked"] is True
        assert svc._library.author_ai_cache.path.is_file()

        clr = svc.clear_library()
        assert clr["ok"] is True
        assert not svc._library.author_ai_cache.path.exists()
        assert svc.get_author_overview()["author_ai"]["checked"] is False

        # Смена модели при активной проверке увеличивает seq и сбрасывает состояние
        with svc._author_ai_lock:
            seq_before = svc._author_ai["seq"]
            svc._author_ai.update({"running": True, "checked": True, "groups": [{"names": ["a", "b"], "confidence": 0.9}]})
        svc.save_settings({"model": "model-other"})
        with svc._author_ai_lock:
            assert svc._author_ai["seq"] == seq_before + 1
            assert svc._author_ai["running"] is False
            assert svc._author_ai["checked"] is False
            assert svc._author_ai["groups"] == []
    finally:
        svc.flush_background_writes()


def test_revert_metadata_fix_three_word_author_without_backup_preserves_middle_name(tmp_path):
    svc, out_root = _make_service(tmp_path)
    try:
        author_full = "Джоанн Кэтлин Роулинг"
        book_dir = out_root / author_full / "Философский камень"
        book_dir.mkdir(parents=True, exist_ok=True)
        out_p = book_dir / "Философский камень_fixed.fb2"
        src_p = tmp_path / "jkr.fb2"
        raw = _fb2_bytes("Философский камень", "Джоанн", "Роулинг", middle="Кэтлин")
        out_p.write_bytes(raw)
        src_p.write_bytes(raw)
        xml_txt = raw.decode("utf-8")
        svc._library.upsert_entry(
            {
                "id": "jkr1",
                "title": "Философский камень",
                "author": author_full,
                "status": "done",
                "finalized": True,
                "save_mode": "library",
                "out_format": "fb2",
                "source_path": str(src_p),
                "book_dir": str(book_dir),
                "output_path": str(out_p),
            },
            session_payload={
                "editor_xml": xml_txt,
                "baseline_editor_xml": xml_txt,
                "edits": [],
                "stats": {"fixed_path": str(out_p), "book_dir": str(book_dir)},
            },
        )
        ed = svc.edit_library_book_metadata("jkr1", {"title": "Философский камень", "author": "Другой Автор"})
        assert ed["ok"] and ed["file_written"], ed

        # Удаляем резервную копию метаданных, чтобы сработал откат без donor_root
        bk_path = svc._meta_backup_path("jkr1")
        if bk_path.exists():
            bk_path.unlink()

        rev = svc.revert_metadata_fix("jkr1")
        assert rev["ok"] is True, rev
        sess = svc._library.load_session("jkr1")
        assert sess is not None
        root = etree.fromstring(sess["editor_xml"].encode("utf-8"))
        assert root.findtext(f".//{{{FB2_NS}}}title-info/{{{FB2_NS}}}author/{{{FB2_NS}}}first-name") == "Джоанн"
        assert root.findtext(f".//{{{FB2_NS}}}title-info/{{{FB2_NS}}}author/{{{FB2_NS}}}middle-name") == "Кэтлин"
        assert root.findtext(f".//{{{FB2_NS}}}title-info/{{{FB2_NS}}}author/{{{FB2_NS}}}last-name") == "Роулинг"
    finally:
        svc.flush_background_writes()
