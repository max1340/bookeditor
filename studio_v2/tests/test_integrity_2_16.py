# -*- coding: utf-8 -*-
"""Этап 17 (2.16): read-only проверка целостности библиотеки.

Проверяет:
- исправные книги (FB2, EPUB, AZW3, native EPUB, черновики, пауза, версии work_id) без ложных тревог;
- повреждённый индекс (без создания quarantine), отсутствующие/битые файлы, лимиты ZIP/XML, несовпадение хешей;
- отсутствующий необязательный исходник при живом готовом файле не считается потерей;
- недоступные тома/устройства (статус ``unavailable``, не ``error``);
- сиротские файлы, остаточные ``.part``/``.tmp``/``.relocate`` и журнал ``recovery/``;
- строгий режим только чтения (байтовое/mtime/sha совпадение до и после проверки);
- фоновую задачу ``StudioService`` с прогрессом, отменой, маршрутами API, отсутствием блокировки UI и RU/EN отчётом.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
import threading
import time
import types
import zipfile
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import diskspace  # noqa: E402
from app.core import i18n  # noqa: E402
from app.core import integrity  # noqa: E402
from app.core.formats.epub_native.projection import ATTR_SIG, NATIVE_NS, make_sig  # noqa: E402
from app.core.formats.export import azw3 as azw3_export  # noqa: E402
from app.server.routes import dispatch  # noqa: E402
from app.server.state import StudioService  # noqa: E402
from test_library_copy_export import make_epub  # noqa: E402


VALID_FB2 = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
    "<description><title-info>"
    "<genre>prose</genre>"
    "<author><first-name>Иван</first-name><last-name>Тестов</last-name></author>"
    "<book-title>Синтетическая книга</book-title>"
    "<lang>ru</lang>"
    "</title-info></description>"
    "<body><section><title><p>Глава 1</p></title>"
    "<p>Обычный абзац синтетического текста для проверки.</p>"
    "</section></body></FictionBook>"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int, str]]:
    """Снимок всех файлов в дереве: rel_path -> (size, mtime_ns, sha256)."""
    out: dict[str, tuple[int, int, str]] = {}
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns, _sha256(p))
    return out


def _write_index(data_dir: Path, entries: list[dict]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "library.json").write_text(
        json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _write_session(data_dir: Path, eid: str, payload: dict) -> Path:
    sdir = data_dir / "sessions"
    sdir.mkdir(parents=True, exist_ok=True)
    p = sdir / f"{eid}.json.gz"
    with gzip.open(p, "wb") as gz:
        gz.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return p


def _make_projection_xml(native_sha: str) -> str:
    sig = make_sig(native_sha)
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
        f'xmlns:native="{NATIVE_NS}" native:sig="{sig}">'
        "<description><title-info>"
        "<author><first-name>Иван</first-name><last-name>Тестов</last-name></author>"
        "<book-title>Нативная книга</book-title><lang>ru</lang>"
        "</title-info></description>"
        '<body><section><p native:ref="0.0">Текст абзаца.</p></section></body>'
        "</FictionBook>"
    )


# ------------------------------------------------------------------ исправные случаи


def test_healthy_books_no_false_alarms_and_readonly(tmp_path):
    data_dir = tmp_path / "data"
    lib_dir = tmp_path / "lib"

    # 1. Готовый FB2 с хешем и без необязательного source_path
    b1_dir = lib_dir / "Иван Тестов" / "Книга 1"
    b1_dir.mkdir(parents=True)
    b1_out = b1_dir / "Книга 1_fixed.fb2"
    b1_out.write_text(VALID_FB2, encoding="utf-8")

    # 2. Готовый EPUB с рабочей копией work
    b2_dir = lib_dir / "Иван Тестов" / "Книга 2"
    b2_dir.mkdir(parents=True)
    b2_out = b2_dir / "Книга 2_fixed.epub"
    make_epub(b2_out)
    (data_dir / "work").mkdir(parents=True)
    b2_work = data_dir / "work" / "e2.fb2"
    b2_work.write_text(VALID_FB2, encoding="utf-8")

    # 3. Готовый AZW3 (собран из валидного FB2)
    b3_dir = lib_dir / "Иван Тестов" / "Книга 3"
    b3_dir.mkdir(parents=True)
    b3_out = b3_dir / "Книга 3_fixed.azw3"
    azw_res = azw3_export.export_azw3(VALID_FB2.encode("utf-8"), b3_out)
    assert azw_res.ok
    b3_work = data_dir / "work" / "e3.fb2"
    b3_work.write_text(VALID_FB2, encoding="utf-8")

    # 4. Черновик FB2 без готового файла + сессия
    b4_work = data_dir / "work" / "e4.fb2"
    b4_work.write_text(VALID_FB2, encoding="utf-8")
    _write_session(data_dir, "e4", {"editor_xml": VALID_FB2})

    # 5. Нативный EPUB черновик (.draft.fb2 + baseline)
    (data_dir / "baselines").mkdir(parents=True)
    b5_base = data_dir / "baselines" / "e5.epub"
    make_epub(b5_base)
    b5_sha = _sha256(b5_base)
    b5_draft = data_dir / "work" / "e5.draft.fb2"
    b5_draft.write_text(_make_projection_xml(b5_sha), encoding="utf-8")

    # 6. Приостановленная книга с живым исходником
    src6 = tmp_path / "src6.fb2"
    src6.write_text(VALID_FB2, encoding="utf-8")

    entries = [
        {
            "id": "e1",
            "title": "Книга 1",
            "author": "Иван Тестов",
            "source_path": str(tmp_path / "deleted_optional_src.fb2"),
            "output_path": str(b1_out),
            "book_dir": str(b1_dir),
            "out_format": "fb2",
            "finalized": True,
            "output_sha256": _sha256(b1_out),
            "output_size": b1_out.stat().st_size,
            "status": "done",
        },
        {
            "id": "e2",
            "title": "Книга 2",
            "author": "Иван Тестов",
            "output_path": str(b2_out),
            "book_dir": str(b2_dir),
            "work_path": str(b2_work),
            "out_format": "epub",
            "finalized": True,
            "status": "done",
        },
        {
            "id": "e3",
            "title": "Книга 3",
            "author": "Иван Тестов",
            "output_path": str(b3_out),
            "book_dir": str(b3_dir),
            "work_path": str(b3_work),
            "out_format": "azw3",
            "finalized": True,
            "status": "done",
        },
        {
            "id": "e4",
            "title": "Черновик 4",
            "author": "Иван Тестов",
            "work_path": str(b4_work),
            "out_format": "fb2",
            "finalized": False,
            "status": "done",
        },
        {
            "id": "e5",
            "title": "Нативная",
            "author": "Иван Тестов",
            "work_path": str(data_dir / "work" / "e5.fb2"),
            "out_format": "epub",
            "pipeline_mode": "native_epub",
            "native_sha256": b5_sha,
            "finalized": False,
            "status": "done",
        },
        {
            "id": "e6",
            "title": "Пауза",
            "author": "Иван Тестов",
            "source_path": str(src6),
            "out_format": "fb2",
            "finalized": False,
            "status": "stopped",
        },
    ]
    _write_index(data_dir, entries)

    before_data = _snapshot_tree(data_dir)
    before_lib = _snapshot_tree(lib_dir)

    report = integrity.run_integrity_check(data_dir, lib_dir, lang="ru")

    assert report["running"] is False
    assert report["cancelled"] is False
    assert report["index_issues"] == []
    assert report["extras"] == []
    assert report["intents"] == []
    assert report["summary"]["total"] == 6
    assert report["summary"]["ok"] == 6
    assert report["summary"]["error"] == 0
    assert report["summary"]["warning"] == 0
    assert report["summary"]["unavailable"] == 0
    by_id = {b["id"]: b for b in report["books"]}
    assert by_id["e1"]["source_missing"] is True
    assert by_id["e1"]["status"] == "ok"

    # Строгий read-only: ни один файл не изменён и не создан.
    assert _snapshot_tree(data_dir) == before_data
    assert _snapshot_tree(lib_dir) == before_lib


def test_work_id_versions_are_checked_independently(tmp_path):
    data_dir = tmp_path / "data"
    lib_dir = tmp_path / "lib"
    bdir = lib_dir / "Автор" / "Роман"
    bdir.mkdir(parents=True)
    fb2_out = bdir / "Роман_fixed.fb2"
    fb2_out.write_text(VALID_FB2, encoding="utf-8")
    missing_epub = bdir / "Роман_fixed.epub"  # вторая версия потеряна

    _write_index(data_dir, [
        {
            "id": "v_fb2",
            "work_id": "work_group_1",
            "title": "Роман",
            "author": "Автор",
            "output_path": str(fb2_out),
            "book_dir": str(bdir),
            "out_format": "fb2",
            "finalized": True,
            "status": "done",
        },
        {
            "id": "v_epub",
            "work_id": "work_group_1",
            "title": "Роман",
            "author": "Автор",
            "output_path": str(missing_epub),
            "book_dir": str(bdir),
            "out_format": "epub",
            "finalized": True,
            "status": "done",
        },
    ])

    report = integrity.run_integrity_check(data_dir, lib_dir)
    by_id = {b["id"]: b for b in report["books"]}
    assert by_id["v_fb2"]["status"] == "ok"
    assert by_id["v_fb2"]["work_id"] == "work_group_1"
    assert by_id["v_epub"]["status"] == "error"
    assert by_id["v_epub"]["issues"][0]["code"] == "output_missing"


# ------------------------------------------------------------------ повреждения и расхождения


def test_corrupt_index_does_not_create_quarantine_file(tmp_path):
    data_dir = tmp_path / "data"
    lib_dir = tmp_path / "lib"
    data_dir.mkdir(parents=True)
    lib_dir.mkdir(parents=True)
    (data_dir / "library.json").write_text("{broken json", encoding="utf-8")

    before = _snapshot_tree(data_dir)
    report = integrity.run_integrity_check(data_dir, lib_dir)

    assert len(report["index_issues"]) == 1
    assert report["index_issues"][0]["code"] == "index_corrupt"
    assert report["summary"]["index_errors"] == 1
    assert list(data_dir.glob("library.corrupt-*.json")) == []
    assert _snapshot_tree(data_dir) == before


def test_detects_corrupt_formats_hash_mismatch_and_limits(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    lib_dir = tmp_path / "lib"
    bdir = lib_dir / "Автор" / "Битые"
    bdir.mkdir(parents=True)

    bad_xml = bdir / "bad.fb2"
    bad_xml.write_text("<FictionBook><unclosed>", encoding="utf-8")

    not_zip = bdir / "notzip.epub"
    not_zip.write_bytes(b"plain text not zip")

    bad_crc_epub = bdir / "badcrc.epub"
    make_epub(bad_crc_epub)
    # Повреждаем байт в сжатых данных одного из членов, оставляя центральный каталог читаемым
    raw_zip = bytearray(bad_crc_epub.read_bytes())
    idx = raw_zip.find(b"<?xml")
    if idx < 0:
        # Перезапишем один байт внутри тела EPUB между заголовком mimetype и центральным каталогом
        idx = len(raw_zip) // 2
    raw_zip[idx] ^= 0x55
    bad_crc_epub.write_bytes(bytes(raw_zip))

    bad_azw3 = bdir / "bad.azw3"
    bad_azw3.write_bytes(b"NOT_MOBI" * 20)

    hash_mismatch_fb2 = bdir / "changed.fb2"
    hash_mismatch_fb2.write_text(VALID_FB2, encoding="utf-8")

    too_big_fb2 = bdir / "big.fb2"
    too_big_fb2.write_text(VALID_FB2, encoding="utf-8")

    entries = [
        {"id": "k_xml", "title": "BadXML", "output_path": str(bad_xml), "book_dir": str(bdir), "out_format": "fb2", "finalized": True},
        {"id": "k_zip", "title": "NotZip", "output_path": str(not_zip), "book_dir": str(bdir), "out_format": "epub", "finalized": True},
        {"id": "k_crc", "title": "BadCRC", "output_path": str(bad_crc_epub), "book_dir": str(bdir), "out_format": "epub", "finalized": True},
        {"id": "k_azw", "title": "BadAZW", "output_path": str(bad_azw3), "book_dir": str(bdir), "out_format": "azw3", "finalized": True},
        {"id": "k_sha", "title": "Hash", "output_path": str(hash_mismatch_fb2), "book_dir": str(bdir), "out_format": "fb2", "finalized": True, "output_sha256": "0" * 64},
        {"id": "k_big", "title": "Big", "output_path": str(too_big_fb2), "book_dir": str(bdir), "out_format": "fb2", "finalized": True},
    ]
    _write_index(data_dir, entries)

    # Проверяем, что для k_big срабатывает лимит чтения
    orig_max = integrity.MAX_MEMBER_BYTES
    monkeypatch.setattr(integrity, "MAX_MEMBER_BYTES", len(VALID_FB2.encode("utf-8")) - 5)
    report = integrity.run_integrity_check(data_dir, lib_dir, entry_ids=["k_big"], scan_orphans=False)
    assert report["books"][0]["issues"][0]["code"] == "output_too_big"
    monkeypatch.setattr(integrity, "MAX_MEMBER_BYTES", orig_max)

    full = integrity.run_integrity_check(data_dir, lib_dir)
    by_id = {b["id"]: b for b in full["books"]}
    assert by_id["k_xml"]["issues"][0]["code"] == "output_corrupt_fb2"
    assert by_id["k_zip"]["issues"][0]["code"] == "output_corrupt_epub"
    assert by_id["k_crc"]["status"] == "error"
    assert by_id["k_crc"]["issues"][0]["code"] == "output_corrupt_epub"
    assert by_id["k_azw"]["issues"][0]["code"] == "output_corrupt_azw3"
    assert by_id["k_sha"]["status"] == "warning"
    assert by_id["k_sha"]["issues"][0]["code"] == "output_hash_mismatch"


def test_draft_native_stale_work_missing_orphans_temps_and_intents(tmp_path):
    data_dir = tmp_path / "data"
    lib_dir = tmp_path / "lib"
    (data_dir / "work").mkdir(parents=True)
    (data_dir / "sessions").mkdir(parents=True)
    (data_dir / "baselines").mkdir(parents=True)
    (data_dir / "recovery").mkdir(parents=True)

    # Финализированный EPUB с пропавшим work -> warning (книга не потеряна)
    ep_dir = lib_dir / "Автор" / "БезWork"
    ep_dir.mkdir(parents=True)
    ep_out = ep_dir / "БезWork_fixed.epub"
    make_epub(ep_out)
    (ep_dir / ".studio-tmp.part").write_bytes(b"leftover")

    # Готовый черновик без work/draft/session -> error (draft_missing)
    # Плюс битая сессия
    (data_dir / "sessions" / "d_miss.json.gz").write_bytes(b"corrupt gzip")

    # Нативный черновик со старым sig и без эталона
    stale_draft = data_dir / "work" / "n_stale.draft.fb2"
    stale_draft.write_text(_make_projection_xml("a" * 64), encoding="utf-8")

    # Сиротские файлы и карантин индекса
    (data_dir / "work" / "orphan_w.fb2").write_text(VALID_FB2, encoding="utf-8")
    (data_dir / "sessions" / "orphan_s.json.gz").write_bytes(b"123")
    (data_dir / "baselines" / "orphan_b.epub").write_bytes(b"123")
    (data_dir / "library.corrupt-20260101.json").write_text("{", encoding="utf-8")
    orphan_lib = lib_dir / "Кто-то" / "Сирота.fb2"
    orphan_lib.parent.mkdir(parents=True)
    orphan_lib.write_text(VALID_FB2, encoding="utf-8")
    (lib_dir / ".Кто-то.relocate").mkdir()

    # Намерения в recovery/
    (data_dir / "recovery" / "op-20260101-11111111.json").write_text(
        json.dumps({"version": 1, "op": "finalize", "op_id": "11111111", "state": "planned"}),
        encoding="utf-8",
    )
    (data_dir / "recovery" / "op-20260101-22222222.json").write_text("{broken", encoding="utf-8")

    _write_index(data_dir, [
        {
            "id": "ep1",
            "title": "БезWork",
            "output_path": str(ep_out),
            "book_dir": str(ep_dir),
            "work_path": str(data_dir / "work" / "ep1.fb2"),
            "out_format": "epub",
            "finalized": True,
            "status": "done",
        },
        {
            "id": "d_miss",
            "title": "Потерянный черновик",
            "work_path": str(data_dir / "work" / "d_miss.fb2"),
            "out_format": "fb2",
            "finalized": False,
            "status": "done",
        },
        {
            "id": "n_stale",
            "title": "Устаревшая проекция",
            "work_path": str(data_dir / "work" / "n_stale.fb2"),
            "out_format": "epub",
            "pipeline_mode": "native_epub",
            "native_sha256": "b" * 64,
            "finalized": False,
            "status": "done",
        },
    ])

    before_data = _snapshot_tree(data_dir)
    before_lib = _snapshot_tree(lib_dir)

    report = integrity.run_integrity_check(data_dir, lib_dir)
    by_id = {b["id"]: b for b in report["books"]}

    ep_codes = {i["code"] for i in by_id["ep1"]["issues"]}
    assert {"work_missing", "temp_leftover"} <= ep_codes
    assert by_id["ep1"]["status"] == "warning"

    dm_codes = {i["code"] for i in by_id["d_miss"]["issues"]}
    assert {"draft_missing", "session_corrupt"} <= dm_codes
    assert by_id["d_miss"]["status"] == "error"

    ns_codes = {i["code"] for i in by_id["n_stale"]["issues"]}
    assert {"projection_stale", "native_baseline_missing"} <= ns_codes

    extra_codes = {e["code"] for e in report["extras"]}
    assert {
        "orphan_work",
        "orphan_session",
        "orphan_baseline",
        "corrupt_index_backup",
        "orphan_library_file",
        "relocate_leftover",
    } <= extra_codes

    intent_codes = {i["code"] for i in report["intents"]}
    assert {"pending_intent", "bad_intent"} <= intent_codes

    # Никаких изменений/удалений даже при наличии битых/сиротских файлов
    assert _snapshot_tree(data_dir) == before_data
    assert _snapshot_tree(lib_dir) == before_lib


def test_recovery_classify_hook_is_called_readonly(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    (data_dir / "recovery").mkdir(parents=True)
    (data_dir / "recovery" / "op-1.json").write_text(
        json.dumps({"version": 1, "op": "relocate", "op_id": "1", "state": "planned"}),
        encoding="utf-8",
    )
    _write_index(data_dir, [])

    seen = {}
    fake_rec = types.SimpleNamespace(
        classify=lambda intent, probe: (
            seen.update(op=intent["op"], has_probe=hasattr(probe, "sha256")) or "roll_forward"
        )
    )
    orig_import = integrity.importlib.import_module
    monkeypatch.setattr(
        integrity.importlib,
        "import_module",
        lambda name: fake_rec if name == "app.core.recovery" else orig_import(name),
    )

    report = integrity.run_integrity_check(data_dir, None, scan_orphans=False)
    assert seen == {"op": "relocate", "has_probe": True}
    assert len(report["intents"]) == 1
    assert report["intents"][0]["params"]["verdict"] == "roll_forward"


def test_unavailable_drive_reported_as_unavailable_not_error(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_index(data_dir, [
        {
            "id": "u1",
            "title": "На отключённом диске",
            "output_path": "Z:\\Books\\book.fb2",
            "out_format": "fb2",
            "finalized": True,
            "status": "done",
        },
        {
            "id": "u_paused",
            "title": "Пауза на отключённом диске",
            "source_path": "Z:\\Sources\\src.fb2",
            "out_format": "fb2",
            "finalized": False,
            "status": "stopped",
        },
    ])

    orig_vol = diskspace.volume_of

    def fake_vol(p):
        if str(p).upper().startswith("Z:"):
            return diskspace.VolumeRef(key="drv:z:", label="Z:", probe="")
        return orig_vol(p)

    monkeypatch.setattr(diskspace, "volume_of", fake_vol)
    report = integrity.run_integrity_check(data_dir, "Z:\\Library")
    by_id = {b["id"]: b for b in report["books"]}

    assert by_id["u1"]["status"] == "unavailable"
    assert by_id["u1"]["issues"][0]["code"] == "output_unavailable"
    assert by_id["u_paused"]["status"] == "unavailable"
    assert by_id["u_paused"]["issues"][0]["code"] == "source_unavailable_paused"
    assert report["summary"]["error"] == 0
    assert report["summary"]["unavailable"] == 2
    assert any(e["code"] == "library_dir_unavailable" for e in report["extras"])


# ------------------------------------------------------------------ фон, отмена, API, RU/EN


def test_service_background_progress_cancel_nonblocking_and_i18n(tmp_path, monkeypatch):
    data_dir = tmp_path / "libdata"
    cfg_path = tmp_path / "settings.json"
    books_dir = tmp_path / "books"
    books_dir.mkdir()

    entries = []
    for i in range(6):
        p = books_dir / f"book_{i}.fb2"
        p.write_text(VALID_FB2, encoding="utf-8")
        entries.append({
            "id": f"b{i}",
            "title": f"Книга {i}",
            "author": "Тест Автор",
            "output_path": str(p),
            "book_dir": str(books_dir),
            "out_format": "fb2",
            "finalized": True,
            "status": "done",
        })
    _write_index(data_dir, entries)

    service = StudioService(config_path=cfg_path, library_data_dir=data_dir)
    service.save_settings({"library_dir": str(books_dir), "ui_lang": "ru"})

    # 1. Полный фоновый прогон через REST-маршруты
    st_code, started = dispatch(service, "POST", "/api/library/integrity/start", {})
    assert st_code == 200 and started["ok"] is True

    # Неблокирующее чтение состояния/библиотеки пока проверка идёт
    t0 = time.monotonic()
    st_i, _ = dispatch(service, "GET", "/api/state", {})
    st_l, _ = dispatch(service, "GET", "/api/library", {})
    assert st_i == 200 and st_l == 200
    assert time.monotonic() - t0 < 1.0

    deadline = time.monotonic() + 10.0
    snap = {}
    while time.monotonic() < deadline:
        code, snap = dispatch(service, "GET", "/api/library/integrity/status", {})
        assert code == 200
        if not snap.get("running"):
            break
        time.sleep(0.02)

    assert snap["running"] is False
    assert snap["cancelled"] is False
    assert snap["summary"]["total"] == 6
    assert snap["summary"]["ok"] == 6

    # 2. Проверка отмены на медленном чтении
    entered = threading.Event()
    release = threading.Event()
    orig_check = integrity._check_one_entry

    def slow_check(*args, **kwargs):
        entered.set()
        release.wait(timeout=2.0)
        return orig_check(*args, **kwargs)

    monkeypatch.setattr(integrity, "_check_one_entry", slow_check)
    _, started2 = dispatch(service, "POST", "/api/library/integrity/start", {})
    assert started2["running"] is True
    assert entered.wait(timeout=3.0)

    c_code, c_res = dispatch(service, "POST", "/api/library/integrity/cancel", {})
    assert c_code == 200 and c_res["ok"] is True
    release.set()

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        _, snap2 = dispatch(service, "GET", "/api/library/integrity/status", {})
        if not snap2.get("running"):
            break
        time.sleep(0.02)
    assert snap2["cancelled"] is True
    assert snap2["done"] < 6

    # 3. Переключение языка отчёта на лету (RU -> EN) без повторного сканирования
    service.save_settings({"ui_lang": "en"})
    _, en_snap = dispatch(service, "GET", "/api/library/integrity/status", {})
    assert en_snap["lang"] == "en"


def test_backend_i18n_integrity_keys_parity():
    ru_keys = {k for k in i18n._STRINGS["ru"] if k.startswith("integrity.")}
    en_keys = {k for k in i18n._STRINGS["en"] if k.startswith("integrity.")}
    assert ru_keys == en_keys
    assert len(ru_keys) >= 30
    for k in ru_keys:
        assert not any("А" <= ch <= "я" or ch in "Ёё" for ch in i18n._STRINGS["en"][k]), k


def test_path_mismatch_book_dir_missing_duplicate_output_and_native_draft_leftover(tmp_path):
    data_dir = tmp_path / "data"
    lib_dir = tmp_path / "lib"
    (data_dir / "work").mkdir(parents=True)

    # book_dir missing
    b1_out = lib_dir / "А" / "Реальный" / "book1.fb2"
    b1_out.parent.mkdir(parents=True)
    b1_out.write_text(VALID_FB2, encoding="utf-8")

    # path_mismatch: output_path вне book_dir
    b2_dir = lib_dir / "А" / "Папка2"
    b2_dir.mkdir(parents=True)
    b2_out = lib_dir / "А" / "Другая" / "book2.fb2"
    b2_out.parent.mkdir(parents=True)
    b2_out.write_text(VALID_FB2, encoding="utf-8")

    # duplicate_output_link
    shared_out = lib_dir / "А" / "Общая" / "shared.fb2"
    shared_out.parent.mkdir(parents=True)
    shared_out.write_text(VALID_FB2, encoding="utf-8")

    # Финализированный native_epub: исправный + с лишним .draft.fb2
    nat_ok_dir = lib_dir / "А" / "NatOk"
    nat_ok_dir.mkdir(parents=True)
    nat_ok_out = nat_ok_dir / "NatOk_fixed.epub"
    make_epub(nat_ok_out)
    nat_ok_sha = _sha256(nat_ok_out)
    nat_ok_work = data_dir / "work" / "nat_ok.fb2"
    nat_ok_work.write_text(_make_projection_xml(nat_ok_sha), encoding="utf-8")

    nat_left_dir = lib_dir / "А" / "NatLeft"
    nat_left_dir.mkdir(parents=True)
    nat_left_out = nat_left_dir / "NatLeft_fixed.epub"
    make_epub(nat_left_out)
    nat_left_sha = _sha256(nat_left_out)
    nat_left_work = data_dir / "work" / "nat_left.fb2"
    nat_left_work.write_text(_make_projection_xml(nat_left_sha), encoding="utf-8")
    (data_dir / "work" / "nat_left.draft.fb2").write_text(_make_projection_xml(nat_left_sha), encoding="utf-8")

    # Исходник внутри library_dir не должен считаться сиротой
    src_in_lib = lib_dir / "А" / "NatOk" / "src.fb2"
    src_in_lib.write_text(VALID_FB2, encoding="utf-8")

    _write_index(data_dir, [
        {
            "id": "pm1",
            "title": "Нет папки",
            "output_path": str(b1_out),
            "book_dir": str(lib_dir / "А" / "Несуществующая"),
            "source_path": str(src_in_lib),
            "out_format": "fb2",
            "finalized": True,
        },
        {
            "id": "pm2",
            "title": "Не в папке",
            "output_path": str(b2_out),
            "book_dir": str(b2_dir),
            "out_format": "fb2",
            "finalized": True,
        },
        {
            "id": "dup1",
            "title": "Дубль 1",
            "output_path": str(shared_out),
            "book_dir": str(shared_out.parent),
            "out_format": "fb2",
            "finalized": True,
        },
        {
            "id": "dup2",
            "title": "Дубль 2",
            "output_path": str(shared_out),
            "book_dir": str(shared_out.parent),
            "out_format": "fb2",
            "finalized": True,
        },
        {
            "id": "nat_ok",
            "title": "Нативный ОК",
            "output_path": str(nat_ok_out),
            "book_dir": str(nat_ok_dir),
            "work_path": str(nat_ok_work),
            "out_format": "epub",
            "pipeline_mode": "native_epub",
            "native_sha256": nat_ok_sha,
            "output_sha256": nat_ok_sha,
            "finalized": True,
        },
        {
            "id": "nat_left",
            "title": "Нативный с остатком",
            "output_path": str(nat_left_out),
            "book_dir": str(nat_left_dir),
            "work_path": str(nat_left_work),
            "out_format": "epub",
            "pipeline_mode": "native_epub",
            "native_sha256": nat_left_sha,
            "unsaved": False,
            "finalized": True,
        },
    ])

    report = integrity.run_integrity_check(data_dir, lib_dir, lang="ru")
    by_id = {b["id"]: b for b in report["books"]}
    assert "book_dir_missing" in {i["code"] for i in by_id["pm1"]["issues"]}
    assert "path_mismatch" in {i["code"] for i in by_id["pm2"]["issues"]}
    assert "duplicate_output_link" in {i["code"] for i in by_id["dup1"]["issues"]}
    assert "duplicate_output_link" in {i["code"] for i in by_id["dup2"]["issues"]}
    assert by_id["nat_ok"]["status"] == "ok"
    assert "draft_leftover" in {i["code"] for i in by_id["nat_left"]["issues"]}
    assert not any(e["path"] == str(src_in_lib) for e in report["extras"])

    # Проверка перевода сообщений при смене языка на лету
    en_report = integrity.localize_report(report, "en")
    for b in en_report["books"]:
        for iss in b["issues"]:
            assert iss["message"]
            assert not any("А" <= ch <= "я" or ch in "Ёё" for ch in iss["message"]), iss["message"]


def test_unavailable_optional_source_on_finalized_book_is_ok(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    lib_dir = tmp_path / "lib"
    out_p = lib_dir / "Автор" / "Книга" / "book.fb2"
    out_p.parent.mkdir(parents=True)
    out_p.write_text(VALID_FB2, encoding="utf-8")

    _write_index(data_dir, [
        {
            "id": "unavail_src",
            "title": "Готовая книга",
            "source_path": "Z:\\OfflineDrive\\orig.fb2",
            "output_path": str(out_p),
            "book_dir": str(out_p.parent),
            "out_format": "fb2",
            "finalized": True,
            "status": "done",
        }
    ])

    orig_vol = diskspace.volume_of
    monkeypatch.setattr(
        diskspace,
        "volume_of",
        lambda p: diskspace.VolumeRef(key="drv:z:", label="Z:", probe="") if str(p).upper().startswith("Z:") else orig_vol(p),
    )

    report = integrity.run_integrity_check(data_dir, lib_dir)
    book = report["books"][0]
    assert book["status"] == "ok"
    assert book["issues"] == []
    assert book["source_missing"] is True


def test_epub_bad_opf_and_drm_detected_as_corrupt_epub(tmp_path):
    data_dir = tmp_path / "data"
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir(parents=True)

    # 1. Битый OPF внутри валидного ZIP
    bad_opf = lib_dir / "bad_opf.epub"
    make_epub(bad_opf)
    with zipfile.ZipFile(bad_opf, "r") as zin:
        items = [(info, zin.read(info.filename)) for info in zin.infolist()]
    with zipfile.ZipFile(bad_opf, "w") as zout:
        for info, raw in items:
            if info.filename.endswith(".opf"):
                zout.writestr(info.filename, b"<package><broken")
            else:
                zout.writestr(info, raw)

    # 2. EPUB с DRM (encryption.xml без разрешённой обфускации шрифтов)
    drm_epub = lib_dir / "drm.epub"
    make_epub(drm_epub)
    with zipfile.ZipFile(drm_epub, "a") as zout:
        zout.writestr(
            "META-INF/encryption.xml",
            '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<EncryptedData><EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/></EncryptedData>'
            "</encryption>",
        )

    _write_index(data_dir, [
        {"id": "bo", "title": "Bad OPF", "output_path": str(bad_opf), "book_dir": str(lib_dir), "out_format": "epub", "finalized": True},
        {"id": "dr", "title": "DRM", "output_path": str(drm_epub), "book_dir": str(lib_dir), "out_format": "epub", "finalized": True},
    ])

    report = integrity.run_integrity_check(data_dir, lib_dir, scan_orphans=False)
    by_id = {b["id"]: b for b in report["books"]}
    assert by_id["bo"]["status"] == "error"
    assert by_id["bo"]["issues"][0]["code"] == "output_corrupt_epub"
    assert by_id["dr"]["status"] == "error"
    assert by_id["dr"]["issues"][0]["code"] == "output_corrupt_epub"
