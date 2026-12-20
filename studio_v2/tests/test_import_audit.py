# -*- coding: utf-8 -*-
"""T17: аудит сценариев импорта книг.

Покрывает add_paths/pick_folder (StudioService), парсинг EPUB/FB2 и прочих
конвертеров, чекпоинты, библиотеку и multipart-загрузку. Тесты полностью
офлайн: сеть и ИИ не используются, все данные живут в tmp_path.
"""

from __future__ import annotations

import builtins
import hashlib
import io
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from lxml import etree

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import library as lib_store  # noqa: E402
from app.core.formats import fb2 as core_fb2  # noqa: E402
from app.core.pipeline import checkpoints as cp  # noqa: E402
from app.server import app as server_app  # noqa: E402
from app.server import state as state_mod  # noqa: E402
from app.server.state import StudioService  # noqa: E402


# ---------------------------------------------------------------------------
# Фикстуры и вспомогательные построители
# ---------------------------------------------------------------------------


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Изолирует %APPDATA% (чекпоинты/настройки) внутри tmp_path."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    return tmp_path


@pytest.fixture
def service(isolated_env):
    return StudioService(
        config_path=isolated_env / "cfg.json",
        library_data_dir=isolated_env / "lib",
    )


def _fb2_text(
    *,
    title: str = "Тестовая книга",
    author_last: str = "Автор",
    paragraph: str = "Первый обычный абзац книги с достаточным количеством слов.",
) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
        'xmlns:l="http://www.w3.org/1999/xlink">\n'
        "  <description><title-info>"
        f"<book-title>{title}</book-title>"
        f"<author><last-name>{author_last}</last-name></author>"
        "<lang>ru</lang>"
        "</title-info></description>\n"
        "  <body><section><title><p>Глава 1</p></title>"
        f"<p>{paragraph}</p>"
        "</section></body>\n"
        "</FictionBook>\n"
    )


def _write_fb2(path: Path, **kwargs) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_fb2_text(**kwargs), encoding="utf-8")
    return path


def _epub_bytes(
    *,
    title: str = "Книга",
    creators: tuple[str, ...] = ("Иван Петров",),
    chapters: dict[str, str | bytes] | None = None,
    container: bool = True,
    container_member: str = "META-INF/container.xml",
    opf_name: str = "OPS/content.opf",
    opf_xml: str | None = None,
    extra_files: dict[str, str | bytes] | None = None,
    encryption: bool = False,
    spine_extra: tuple[str, ...] = (),
) -> bytes:
    if chapters is None:
        chapters = {
            "OPS/ch1.xhtml": "<html><body><p>Первый абзац книги.</p></body></html>"
        }
    if opf_xml is None:
        creator_xml = "".join(f"<dc:creator>{c}</dc:creator>" for c in creators)
        items: list[str] = []
        refs: list[str] = []
        for idx, name in enumerate(chapters):
            iid = f"c{idx}"
            href = name.split("/", 1)[1] if "/" in name else name
            items.append(
                f'<item id="{iid}" href="{href}" media-type="application/xhtml+xml"/>'
            )
            refs.append(f'<itemref idref="{iid}"/>')
        for idx, href in enumerate(spine_extra):
            iid = f"m{idx}"
            items.append(
                f'<item id="{iid}" href="{href}" media-type="application/xhtml+xml"/>'
            )
            refs.append(f'<itemref idref="{iid}"/>')
        opf_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:title>{title}</dc:title>{creator_xml}<dc:language>ru</dc:language>"
            "</metadata>"
            f"<manifest>{''.join(items)}</manifest>"
            f"<spine>{''.join(refs)}</spine>"
            "</package>"
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if container:
            zf.writestr(
                container_member,
                '<?xml version="1.0"?><container version="1.0" '
                'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                f'<rootfiles><rootfile full-path="{opf_name}" '
                'media-type="application/oebps-package+xml"/></rootfiles></container>',
            )
        zf.writestr(opf_name, opf_xml)
        for name, data in chapters.items():
            zf.writestr(name, data)
        if encryption:
            zf.writestr("META-INF/encryption.xml", "<encryption/>")
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)
    return buf.getvalue()


def _zip_bytes(files: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _ckpt_payload(src: Path, preset: str, **extra) -> dict:
    payload = {
        "version": cp.CHECKPOINT_VERSION,
        "source_sha256": cp.make_checkpoint_sig(src),
        "preset_sig": preset,
        "proofread_mode": "smart",
        "total_batches": 5,
        "completed_batches": 2,
        "updated_at": time.time(),
    }
    payload.update(extra)
    return payload


def _multipart_body(boundary: str, parts: list[tuple[list[str], bytes]]) -> bytes:
    chunks: list[bytes] = []
    for headers, data in parts:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        for header in headers:
            chunks.append(f"{header}\r\n".encode("utf-8"))
        chunks.append(b"\r\n")
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# 1. add_paths через StudioService
# ---------------------------------------------------------------------------


def test_add_paths_imports_fb2_epub_and_fb2_zip_with_special_names(service, tmp_path):
    fb2_path = _write_fb2(
        tmp_path / "Книга с пробелами и спецсимволами (тест) №1.FB2",
        title="Спецсимволы",
    )
    epub_path = tmp_path / "Роман.EPUB"
    epub_path.write_bytes(_epub_bytes(title="Роман в EPUB"))
    fb2_zip_path = tmp_path / "Архив.fb2.zip"
    fb2_zip_path.write_bytes(
        _zip_bytes({"book.fb2": _fb2_text(title="Книга из архива")})
    )

    res = service.add_paths([str(fb2_path), str(epub_path), str(fb2_zip_path)])

    assert res["ok"] is True
    assert res["added"] == 3
    assert len(res["added_ids"]) == 3
    assert res["skipped"] == 0
    assert res["rejected"] == []
    assert res["rejected_items"] == []
    assert res["errors"] == []
    assert res["warnings"] == []
    assert res["summary"] == {
        "added": 3,
        "skipped": 0,
        "rejected": 0,
        "errors": 0,
        "warnings": 0,
    }
    assert [q["ext"] for q in res["queue"]] == ["FB2", "EPUB", "FB2.ZIP"]
    assert [q["id"] for q in res["queue"]] == res["added_ids"]
    assert res["active_id"] == res["added_ids"][0]
    assert all(q["book_title"] for q in res["queue"])


def test_add_paths_rejects_unsupported_extension(service, tmp_path):
    pdf = tmp_path / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")

    res = service.add_paths([str(pdf)])

    assert res["ok"] is True
    assert res["added"] == 0
    assert res["rejected"] == ["notes.pdf"]
    assert len(res["rejected_items"]) == 1
    issue = res["rejected_items"][0]
    assert issue["kind"] == "rejected"
    assert issue["reason"] == "unsupported_extension"
    assert res["summary"]["rejected"] == 1
    assert res["queue"] == []
    assert res["active_id"] is None


def test_add_paths_directory_is_rejected_or_expanded(service, tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    _write_fb2(folder / "book.fb2")
    (folder / "notes.pdf").write_text("не книга", encoding="utf-8")

    rejected = service.add_paths([str(folder)])
    assert rejected["added"] == 0
    assert rejected["rejected_items"][0]["reason"] == "is_directory"

    expanded = service.add_paths([str(folder)], source="folder")
    assert expanded["added"] == 1
    assert expanded["queue"][0]["name"] == "book.fb2"
    reasons = {it["reason"] for it in expanded["rejected_items"]}
    assert "unsupported_extension" in reasons


def test_add_paths_unreadable_and_locked_files_do_not_crash(service, tmp_path, monkeypatch):
    locked = _write_fb2(tmp_path / "locked.fb2")
    unreadable = _write_fb2(tmp_path / "unreadable.fb2")
    locked_resolved = str(locked.resolve())
    unreadable_resolved = str(unreadable.resolve())
    real_open = builtins.open

    def fake_open(file, *args, **kwargs):
        try:
            target = str(Path(file).resolve())
        except Exception:
            target = str(file)
        if target == locked_resolved:
            raise PermissionError("locked by test")
        if target == unreadable_resolved:
            raise OSError("unreadable by test")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)

    res = service.add_paths([str(locked), str(unreadable)])

    assert res["ok"] is True
    assert res["added"] == 0
    assert res["errors"] == []
    reasons = {it["reason"] for it in res["rejected_items"]}
    assert reasons == {"locked", "unreadable"}
    assert res["summary"]["rejected"] == 2


def test_add_paths_duplicate_in_queue_and_library(service, tmp_path):
    book = _write_fb2(tmp_path / "dup.fb2")

    first = service.add_paths([str(book), str(book)])
    assert first["added"] == 1
    assert first["skipped"] == 1
    assert first["skipped_items"][0]["reason"] == "duplicate_in_queue"

    lib_book = _write_fb2(tmp_path / "in_library.fb2")
    entry_id = lib_store.make_entry_id(lib_book)
    service._library.upsert_entry(
        {"id": entry_id, "source_path": str(lib_book.resolve())}
    )

    second = service.add_paths([str(lib_book)])
    assert second["added"] == 0
    assert second["skipped"] == 1
    assert second["skipped_items"][0]["reason"] == "duplicate_in_library"


def test_add_paths_browser_upload_dedup_by_sha(service, tmp_path):
    content = _fb2_text(title="Браузерная загрузка").encode("utf-8")
    sha = hashlib.sha256(content).hexdigest()

    upload_a = tmp_path / "fb2-repair-upload-aaa"
    upload_b = tmp_path / "fb2-repair-upload-bbb"
    upload_c = tmp_path / "fb2-repair-upload-ccc"
    for folder in (upload_a, upload_b, upload_c):
        folder.mkdir()
    file_a = upload_a / "book.fb2"
    file_b = upload_b / "copy.fb2"
    file_c = upload_c / "third.fb2"
    for path in (file_a, file_b, file_c):
        path.write_bytes(content)

    first = service.add_paths([str(file_a)])
    assert first["added"] == 1
    assert first["queue"][0]["id"] == first["added_ids"][0]

    second = service.add_paths([str(file_b)])
    assert second["added"] == 0
    assert second["skipped"] == 1
    issue = second["skipped_items"][0]
    assert issue["reason"] == "duplicate_in_queue"
    assert issue["details"]["source_sha256"] == sha

    service._library.upsert_entry(
        {
            "id": "lib_sha_entry",
            "source_path": str(tmp_path / "other_source.fb2"),
            "source_sha256": sha,
        }
    )
    # Новый экземпляр сервиса: очередь пуста, но в библиотеке уже есть SHA.
    fresh = StudioService(
        config_path=tmp_path / "cfg.json",
        library_data_dir=tmp_path / "lib",
    )
    third = fresh.add_paths([str(file_c)])
    assert third["added"] == 0
    assert third["skipped"] == 1
    assert third["skipped_items"][0]["reason"] == "duplicate_in_library"


def test_add_paths_response_contract_and_queue_consistency(service, tmp_path):
    a = _write_fb2(tmp_path / "a.fb2", title="Книга A")
    b = _write_fb2(tmp_path / "b.fb2", title="Книга B")

    res = service.add_paths([str(a), str(b)])

    required = {
        "added",
        "added_ids",
        "skipped",
        "skipped_items",
        "rejected",
        "rejected_items",
        "errors",
        "warnings",
        "summary",
        "queue",
        "active_id",
    }
    assert required.issubset(res.keys())
    assert res["added"] == 2
    assert res["summary"]["added"] == 2
    assert len(res["queue"]) == 2
    assert [q["id"] for q in res["queue"]] == res["added_ids"]
    assert res["active_id"] == res["added_ids"][0]
    assert all(q["status"] == "pending" for q in res["queue"])
    assert all(Path(q["path"]).is_file() for q in res["queue"])


# ---------------------------------------------------------------------------
# 2. pick_folder
# ---------------------------------------------------------------------------


class _FolderBridge:
    def __init__(self, folder: Path):
        self.folder = folder

    def pick_folder(self):
        return [str(self.folder)]


def test_pick_folder_nested_and_unsupported(service, tmp_path):
    folder = tmp_path / "library"
    deep = folder / "sub" / "deep"
    deep.mkdir(parents=True)
    _write_fb2(deep / "book.fb2")
    (folder / "sub" / "other.epub").write_bytes(_epub_bytes(title="Вложенная"))
    (folder / "readme.pdf").write_text("не книга", encoding="utf-8")

    service.attach_native_bridge(_FolderBridge(folder))
    res = service.pick_folder()

    assert res["ok"] is True
    assert res["added"] == 2
    assert len(res["queue"]) == 2
    reasons = {it["reason"] for it in res["rejected_items"]}
    assert "unsupported_extension" in reasons
    assert any(it["name"] == "readme.pdf" for it in res["rejected_items"])


def test_pick_folder_permission_and_os_errors(service, tmp_path, monkeypatch):
    folder = tmp_path / "denied"
    folder.mkdir()
    service.attach_native_bridge(_FolderBridge(folder))

    def deny(_path):
        raise PermissionError("access denied")

    monkeypatch.setattr(state_mod.os, "scandir", deny)
    res = service.pick_folder()
    assert res["ok"] is False
    assert res["error"] == "permission_denied"
    assert res["message"]
    assert res["added"] == 0

    def fail(_path):
        raise OSError("io failure")

    monkeypatch.setattr(state_mod.os, "scandir", fail)
    res2 = service.pick_folder()
    assert res2["ok"] is False
    assert res2["error"] == "unreadable"
    assert res2["message"]
    assert res2["added"] == 0


def test_pick_folder_scan_limit(service, tmp_path, monkeypatch):
    folder = tmp_path / "many"
    folder.mkdir()
    for idx in range(3):
        _write_fb2(folder / f"book_{idx}.fb2", title=f"Книга {idx}")

    monkeypatch.setattr(state_mod, "MAX_FOLDER_SCAN_FILES", 2)
    service.attach_native_bridge(_FolderBridge(folder))
    res = service.pick_folder()

    assert res["ok"] is True
    assert res["added"] == 2
    assert any(w.get("reason") == "scan_limit_reached" for w in res["warnings"])


# ---------------------------------------------------------------------------
# 3. Парсинг EPUB
# ---------------------------------------------------------------------------


def test_epub_container_case_insensitive_and_missing_container():
    raw_case = _epub_bytes(
        title="Регистр контейнера",
        container_member="meta-inf/CONTAINER.XML",
    )
    xml_case = core_fb2._epub_to_fb2_v2(raw_case)
    root_case = etree.fromstring(xml_case.encode("utf-8"))
    assert root_case.findtext(".//{*}book-title") == "Регистр контейнера"
    assert "Первый абзац книги." in "".join(root_case.itertext())

    raw_no_container = _epub_bytes(title="Без контейнера", container=False)
    xml_no_container = core_fb2._epub_to_fb2_v2(raw_no_container)
    root_no_container = etree.fromstring(xml_no_container.encode("utf-8"))
    assert root_no_container.findtext(".//{*}book-title") == "Без контейнера"
    assert "Первый абзац книги." in "".join(root_no_container.itertext())


def test_epub_broken_opf_warns_and_falls_back():
    warnings: list[str] = []
    raw = _epub_bytes(opf_xml="<broken", title="Битый OPF")
    xml = core_fb2._epub_to_fb2_v2(raw, warnings=warnings)
    root = etree.fromstring(xml.encode("utf-8"))
    assert "Первый абзац книги." in "".join(root.itertext())
    assert any("OPF" in w for w in warnings)


def test_epub_missing_chapter_warning(monkeypatch):
    warnings: list[str] = []
    raw = _epub_bytes(spine_extra=("missing.xhtml",))
    real_resolve = core_fb2._resolve_zip_member

    def resolve_with_missing(base_dir, href, exact_names, lower_map):
        if href == "missing.xhtml":
            return "OPS/missing.xhtml"
        return real_resolve(base_dir, href, exact_names, lower_map)

    monkeypatch.setattr(core_fb2, "_resolve_zip_member", resolve_with_missing)
    xml = core_fb2._epub_to_fb2_v2(raw, warnings=warnings)
    root = etree.fromstring(xml.encode("utf-8"))
    assert "Первый абзац книги." in "".join(root.itertext())
    assert any("Глава не найдена" in w and "missing.xhtml" in w for w in warnings)


def test_epub_cp1251_chapter_decoded():
    chapter = (
        '<?xml version="1.0" encoding="windows-1251"?>'
        "<html><body><p>Привет мир это текст главы.</p></body></html>"
    ).encode("cp1251")
    raw = _epub_bytes(chapters={"OPS/ch1.xhtml": chapter})
    xml = core_fb2._epub_to_fb2_v2(raw)
    root = etree.fromstring(xml.encode("utf-8"))
    text = "".join(root.itertext())
    assert "Привет мир это текст главы." in text


def test_epub_empty_drm_and_bad_zip_raise_value_error():
    with pytest.raises(ValueError):
        core_fb2._epub_to_fb2_v2(_zip_bytes({}))

    with pytest.raises(ValueError, match="DRM"):
        core_fb2._epub_to_fb2_v2(_epub_bytes(encryption=True))

    with pytest.raises(ValueError):
        core_fb2._epub_to_fb2_v2(b"not a zip archive")


def test_epub_multiple_authors_and_fio():
    raw_many = _epub_bytes(creators=("Иван Петров", "Мария Сидорова"))
    root_many = etree.fromstring(core_fb2._epub_to_fb2_v2(raw_many).encode("utf-8"))
    authors = root_many.findall(".//{*}author")
    assert len(authors) == 2
    assert authors[0].findtext("{*}first-name") == "Иван"
    assert authors[0].findtext("{*}last-name") == "Петров"
    assert authors[1].findtext("{*}first-name") == "Мария"
    assert authors[1].findtext("{*}last-name") == "Сидорова"

    raw_fio = _epub_bytes(creators=("Грошев Николай Геннадьевич",))
    root_fio = etree.fromstring(core_fb2._epub_to_fb2_v2(raw_fio).encode("utf-8"))
    author = root_fio.find(".//{*}author")
    assert author.findtext("{*}first-name") == "Николай"
    assert author.findtext("{*}middle-name") == "Геннадьевич"
    assert author.findtext("{*}last-name") == "Грошев"


# ---------------------------------------------------------------------------
# 4. Парсинг FB2
# ---------------------------------------------------------------------------


def test_fb2_encodings_and_wrong_declaration():
    base = _fb2_text(title="Кодировка")

    wrong_decl = base.replace('encoding="utf-8"', 'encoding="windows-1251"')
    tree, enc = core_fb2._parse_fb2_root(wrong_decl.encode("utf-8"))
    assert enc == "utf-8"
    assert "Кодировка" in "".join(tree.getroot().itertext())

    cp1251_text = base.replace('encoding="utf-8"', 'encoding="windows-1251"')
    tree, enc = core_fb2._parse_fb2_root(cp1251_text.encode("cp1251"))
    assert enc == "windows-1251"
    assert "Кодировка" in "".join(tree.getroot().itertext())

    tree, enc = core_fb2._parse_fb2_root(base.encode("utf-16"))
    assert enc == "utf-16"
    assert "Кодировка" in "".join(tree.getroot().itertext())

    tree, enc = core_fb2._parse_fb2_root(base.encode("utf-8-sig"))
    assert enc == "utf-8"
    assert "Кодировка" in "".join(tree.getroot().itertext())


def test_fb2_ctrl_chars_removed():
    raw = _fb2_text(paragraph="До\x01середина\x0bпосле").encode("utf-8")
    tree, _enc = core_fb2._parse_fb2_root(raw)
    text = "".join(tree.getroot().itertext())
    assert "\x01" not in text
    assert "\x0b" not in text
    assert "До" in text and "середина" in text and "после" in text


def test_fb2_invalid_inputs_raise_value_error():
    with pytest.raises(ValueError):
        core_fb2._parse_fb2_root(b"<html><body>not fb2</body></html>")
    with pytest.raises(ValueError):
        core_fb2._parse_fb2_root(b"")
    with pytest.raises(ValueError):
        core_fb2._parse_fb2_root(b"not xml at all")


# ---------------------------------------------------------------------------
# 5. Прочие конвертеры
# ---------------------------------------------------------------------------


def test_converters_zip_docx_txt_html_opf():
    with pytest.raises(ValueError):
        core_fb2.convert_to_fb2(b"not a zip", "book.zip")
    with pytest.raises(ValueError):
        core_fb2.convert_to_fb2(b"not a zip", "book.docx")

    zip_without_fb2 = _zip_bytes({"readme.txt": "нет книги"})
    with pytest.raises(ValueError):
        core_fb2.convert_to_fb2(zip_without_fb2, "book.zip")

    zip_upper_fb2 = _zip_bytes({"BOOK.FB2": _fb2_text(title="Верхний регистр")})
    xml_zip = core_fb2.convert_to_fb2(zip_upper_fb2, "book.zip")
    root_zip = etree.fromstring(xml_zip.encode("utf-8"))
    assert root_zip.findtext(".//{*}book-title") == "Верхний регистр"

    with pytest.raises(ValueError):
        core_fb2.convert_to_fb2(b"   \n\t  ", "book.txt")

    html = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<html><body><p>Текст из HTML.</p></body></html>"
    ).encode("utf-8")
    xml_html = core_fb2.convert_to_fb2(html, "book.html")
    root_html = etree.fromstring(xml_html.encode("utf-8"))
    assert "Текст из HTML." in "".join(root_html.itertext())

    opf_no_ns = b"<package><metadata/></package>"
    xml_opf = core_fb2.convert_to_fb2(opf_no_ns, "book.opf")
    root_opf = etree.fromstring(xml_opf.encode("utf-8"))
    assert root_opf.tag.endswith("FictionBook")


# ---------------------------------------------------------------------------
# 6. Чекпоинты
# ---------------------------------------------------------------------------


def test_checkpoint_preset_change_keeps_old_checkpoint(tmp_path):
    src = _write_fb2(tmp_path / "book.fb2")
    ckpt_dir = tmp_path / "checkpoints"
    preset_a = cp.make_checkpoint_preset_sig("smart", 25)
    preset_b = cp.make_checkpoint_preset_sig("full", 40)

    cp.save_proofread_checkpoint(
        src, _ckpt_payload(src, preset_a), checkpoint_dir=ckpt_dir, preset_sig=preset_a
    )
    path_a = cp.get_proofread_checkpoint_path(
        src, checkpoint_dir=ckpt_dir, preset_sig=preset_a
    )
    assert path_a.is_file()

    cp.save_proofread_checkpoint(
        src, _ckpt_payload(src, preset_b), checkpoint_dir=ckpt_dir, preset_sig=preset_b
    )
    path_b = cp.get_proofread_checkpoint_path(
        src, checkpoint_dir=ckpt_dir, preset_sig=preset_b
    )
    assert path_b.is_file()
    assert path_a.is_file()
    assert path_a != path_b

    loaded_a = cp.load_proofread_checkpoint(
        src, "smart", checkpoint_dir=ckpt_dir, preset_sig=preset_a
    )
    assert loaded_a is not None
    assert loaded_a["preset_sig"] == preset_a


def test_checkpoint_info_edits_only_has_progress_flag(tmp_path):
    src = _write_fb2(tmp_path / "book.fb2")
    ckpt_dir = tmp_path / "checkpoints"
    preset = cp.make_checkpoint_preset_sig("smart", 25)
    payload = {
        "version": cp.CHECKPOINT_VERSION,
        "source_sha256": cp.make_checkpoint_sig(src),
        "preset_sig": preset,
        "proofread_mode": "smart",
        "offline_edits": [
            {
                "kind": "proofread",
                "p_idx": 0,
                "span_before": "а",
                "span_after": "б",
            }
        ],
        "updated_at": time.time(),
    }
    cp.save_proofread_checkpoint(
        src, payload, checkpoint_dir=ckpt_dir, preset_sig=preset
    )

    info = cp.get_proofread_checkpoint_info(src, checkpoint_dir=ckpt_dir)
    assert info is not None
    assert "has_progress" in info
    assert info["has_offline_edits"] is True
    assert info["offline_edits_count"] == 1
    # Для edits-only has_progress=False: прогресс правок отражается отдельным
    # флагом has_offline_edits, а не общим has_progress.
    assert info["has_progress"] is False


def test_corrupt_checkpoint_json_not_silently_deleted(tmp_path):
    src = _write_fb2(tmp_path / "book.fb2")
    ckpt_dir = tmp_path / "checkpoints"
    ckpt_dir.mkdir()
    corrupt = ckpt_dir / "proofread_deadbeef.json"
    corrupt.write_text("{broken json", encoding="utf-8")

    assert cp.get_proofread_checkpoint_info(src, checkpoint_dir=ckpt_dir) is None
    assert cp.load_proofread_checkpoint(src, "smart", checkpoint_dir=ckpt_dir) is None
    assert corrupt.is_file()
    assert corrupt.read_text(encoding="utf-8") == "{broken json"


# ---------------------------------------------------------------------------
# 7. Библиотека
# ---------------------------------------------------------------------------


def test_library_corrupt_index_quarantined(tmp_path):
    data_dir = tmp_path / "libdata"
    data_dir.mkdir()
    index = data_dir / "library.json"
    index.write_text("{broken json", encoding="utf-8")

    store = lib_store.LibraryStore(data_dir)
    assert store.list_entries() == []

    quarantined = list(data_dir.glob("library.corrupt-*.json"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == "{broken json"


def test_library_author_title_collision_and_backup(tmp_path):
    root = tmp_path / "library_root"
    src1 = _write_fb2(tmp_path / "a" / "book.fb2", title="Книга")
    src2 = _write_fb2(tmp_path / "b" / "book.fb2", title="Книга")

    book_dir1, output1, _backup1 = lib_store.resolve_library_book_paths(
        root, author="Иван Петров", title="Книга", source_path=src1
    )
    assert output1.parent == book_dir1
    # Занимаем папку другой книгой (backup с другим именем).
    (book_dir1 / "backup").mkdir(parents=True)
    (book_dir1 / "backup" / "other.fb2").write_text("other", encoding="utf-8")

    book_dir2, output2, _backup2 = lib_store.resolve_library_book_paths(
        root, author="Иван Петров", title="Книга", source_path=src2
    )
    assert book_dir2 != book_dir1
    assert book_dir2.name.startswith("Книга_")
    assert output2.parent == book_dir2

    backup_path = tmp_path / "backup_root" / "book.fb2"
    src1.write_text("AAA", encoding="utf-8")
    src2.write_text("BBB", encoding="utf-8")
    first = lib_store.ensure_source_backup(src1, backup_path)
    assert first == backup_path
    assert backup_path.read_text(encoding="utf-8") == "AAA"

    second = lib_store.ensure_source_backup(src2, backup_path)
    assert second is not None
    assert second != backup_path
    assert second.is_file()
    assert second.read_text(encoding="utf-8") == "BBB"
    assert backup_path.read_text(encoding="utf-8") == "AAA"

    again = lib_store.ensure_source_backup(src1, backup_path)
    assert again == backup_path


# ---------------------------------------------------------------------------
# 8. HTTP upload / multipart
# ---------------------------------------------------------------------------


def test_parse_multipart_rfc5987_and_special_chars():
    boundary = "BOUNDARY123"
    encoded_name = "%D0%9A%D0%BD%D0%B8%D0%B3%D0%B0%20%D1%82%D0%B5%D1%81%D1%82.fb2"
    body = _multipart_body(
        boundary,
        [
            (
                [
                    'Content-Disposition: form-data; name="file"; '
                    f"filename*=UTF-8''{encoded_name}",
                    "Content-Type: application/octet-stream",
                ],
                b"DATA",
            )
        ],
    )
    parts = server_app._parse_multipart(
        body, f"multipart/form-data; boundary={boundary}"
    )
    assert len(parts) == 1
    assert parts[0].filename == "Книга тест.fb2"
    assert parts[0].data == b"DATA"

    body_special = _multipart_body(
        boundary,
        [
            (
                [
                    'Content-Disposition: form-data; name="file"; '
                    'filename="a;b=c.fb2"',
                    "Content-Type: application/octet-stream",
                ],
                b"SPECIAL",
            )
        ],
    )
    parts_special = server_app._parse_multipart(
        body_special, f"multipart/form-data; boundary={boundary}"
    )
    assert len(parts_special) == 1
    assert parts_special[0].filename == "a;b=c.fb2"
    assert parts_special[0].data == b"SPECIAL"

    body_path = _multipart_body(
        boundary,
        [
            (
                [
                    'Content-Disposition: form-data; name="file"; '
                    'filename="C:\\\\\\\\tmp\\\\\\\\book.fb2"',
                    "Content-Type: application/octet-stream",
                ],
                b"PATH",
            )
        ],
    )
    parts_path = server_app._parse_multipart(
        body_path, f"multipart/form-data; boundary={boundary}"
    )
    assert parts_path[0].filename == "book.fb2"


def test_upload_endpoint_returns_400_with_issues(isolated_env):
    service = StudioService(
        config_path=isolated_env / "cfg.json",
        library_data_dir=isolated_env / "lib",
    )
    server = server_app.create_server(service=service, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"

        boundary = "BOUNDARY400"
        body = _multipart_body(
            boundary,
            [
                (
                    ['Content-Disposition: form-data; name="note"'],
                    b"no file here",
                )
            ],
        )
        req = urllib.request.Request(
            base + "/api/books/upload",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=10)
        err = exc_info.value
        assert err.code == 400
        payload = json.loads(err.read().decode("utf-8"))
        assert payload["ok"] is False
        assert payload["issues"]
        assert payload["issues"][0]["reason"] == "no_files"

        req_bad = urllib.request.Request(
            base + "/api/books/upload",
            data=b"raw body without boundary",
            headers={"Content-Type": "multipart/form-data"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info2:
            urllib.request.urlopen(req_bad, timeout=10)
        err2 = exc_info2.value
        assert err2.code == 400
        payload2 = json.loads(err2.read().decode("utf-8"))
        assert payload2["ok"] is False
        assert payload2["issues"]
        assert payload2["issues"][0]["reason"] == "missing_boundary"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_encrypted_epub_preserves_probe_rejection(service, tmp_path):
    src = tmp_path / "protected.epub"
    src.write_bytes(_epub_bytes(encryption=True))
    result = service.add_paths([str(src)])
    assert result["rejected"] == [src.name]
    assert result["rejected_items"][0]["reason"] == "drm"
    assert result["summary"]["rejected"] == 1
    assert not result["errors"]
