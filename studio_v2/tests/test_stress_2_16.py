# -*- coding: utf-8 -*-
"""Этап 19 (2.16): стресс-тесты в отдельном дочернем процессе на синтетических FB2 и EPUB.

Каждый тест создаёт изолированный временный профиль (``FB2RS_TEST_PROFILE``,
``APPDATA``/``LOCALAPPDATA``, библиотека и исходники внутри ``tmp_path``),
прерывает собственный дочерний процесс в детерминированных точках ``FB2RS_CRASH_POINT``
(``os._exit(86)``), проверяет повторный обрыв самого восстановления (``recovery.mid_action``)
и два последовательных чистых запуска:
* согласованность индекса, хеши ``output_sha256``, читаемость FB2/EPUB, отсутствие ``.part``;
* сохранность последней подтверждённой версии;
* идемпотентность повторного запуска (действия не повторяются).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
STUDIO_DIR = TESTS_DIR.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import durable  # noqa: E402
from app.core.formats import xsd as fbs  # noqa: E402
from app.core.formats.epub_native.archive import EpubArchive  # noqa: E402

WORKER_SCRIPT = TESTS_DIR / "_stress_worker_2_16.py"
CHILD_TIMEOUT_SEC = 60
MAX_RETRIES = 3


def _sha256(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _assert_readable_fb2(path: Path) -> str:
    raw = path.read_bytes()
    root = fbs._parse_xml_bytes(raw)
    assert root.tag.rsplit("}", 1)[-1].lower() == "fictionbook"
    return raw.decode("utf-8", errors="replace")


def _assert_readable_epub(path: Path) -> list[str]:
    with EpubArchive.open(path) as arch:
        assert arch.names and arch.names[0] == "mimetype"
        return list(arch.names)


def _child_env(profile: Path, crash_point: str = "") -> dict[str, str]:
    appdata = profile / "appdata"
    local = profile / "localappdata"
    appdata.mkdir(parents=True, exist_ok=True)
    local.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["FB2RS_TEST_PROFILE"] = str(profile)
    if crash_point:
        env["FB2RS_CRASH_POINT"] = crash_point
    else:
        env.pop("FB2RS_CRASH_POINT", None)
    env["APPDATA"] = str(appdata)
    env["LOCALAPPDATA"] = str(local)
    env["FB2_STUDIO_UI_LANG"] = "ru"
    env["FB2_STUDIO_NO_WEB"] = "1"
    env["FB2_STUDIO_NO_AUTO_AUDIT"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(STUDIO_DIR) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def _run_worker(
    profile: Path,
    action: str,
    payload: dict | None = None,
    *,
    crash_point: str = "",
    expect_crash: bool = False,
    timeout: int = CHILD_TIMEOUT_SEC,
) -> dict:
    payload_dir = profile / "_payloads"
    payload_dir.mkdir(parents=True, exist_ok=True)
    payload_file = payload_dir / f"{action}_{uuid.uuid4().hex[:8]}.json"
    payload_file.write_text(json.dumps(payload or {}, ensure_ascii=False), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(WORKER_SCRIPT), action, str(payload_file)],
        env=_child_env(profile, crash_point),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if expect_crash:
        assert proc.returncode == durable.CRASH_EXIT_CODE, (
            f"Ожидался аварийный выход {durable.CRASH_EXIT_CODE} в точке {crash_point!r}, "
            f"получен {proc.returncode}.\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )
        return {}
    assert proc.returncode == 0, (
        f"Воркер {action} завершился с кодом {proc.returncode}.\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    return json.loads(proc.stdout)


def _book_outputs(profile: Path, ext: str = ".fb2") -> list[Path]:
    root = profile / "Books"
    if not root.is_dir():
        return []
    return sorted(f for f in root.rglob(f"*{ext}") if f.is_file() and f.parent.name.lower() != "backup")


def _intents(profile: Path) -> list[Path]:
    rec_dir = profile / "lib" / "recovery"
    return sorted(rec_dir.glob("op-*.json")) if rec_dir.is_dir() else []


def _parts(profile: Path) -> list[Path]:
    out = []
    for sub in ("lib", "Books", "adjacent"):
        root = profile / sub
        if root.is_dir():
            out.extend(p for p in root.rglob("*.part") if p.is_file())
    return sorted(out)


def _recover_twice(profile: Path, *, crash_mid_recovery: bool = True) -> tuple[dict, dict]:
    """Опционально обрывает само восстановление в ``recovery.mid_action``, затем дважды запускает чистое."""
    if crash_mid_recovery:
        _run_worker(profile, "recover", crash_point="recovery.mid_action", expect_crash=True)
    r1 = _run_worker(profile, "recover")
    r2 = _run_worker(profile, "recover")
    rep2 = r2["recovery_status"]["report"]
    assert rep2["recovered"] == 0 and rep2["rolled_back"] == 0
    assert rep2["conflicts"] == 0 and rep2["errors"] == 0
    assert r2["entries"] == r1["entries"]
    assert r2["aliases"] == r1["aliases"]
    assert r2["batches"] == r1["batches"]
    assert _intents(profile) == []
    assert _parts(profile) == []
    return r1, r2


def _entry_by_id(res: dict, eid: str) -> dict:
    return next(e for e in res["entries"] if e["id"] == eid)


def _assert_integrity_clean(res: dict, *, allow_warnings: set[str] | None = None) -> None:
    allow = allow_warnings or set()
    summary = res["integrity_summary"]
    assert summary["error"] == 0, res["integrity_books"]
    assert summary["index_errors"] == 0, res["integrity_summary"]
    for b in res["integrity_books"]:
        for iss in b.get("issues") or []:
            assert iss["severity"] != "error", b
            if iss["code"] not in allow:
                assert iss["code"] != "output_hash_mismatch", b
                assert iss["code"] != "output_size_mismatch", b
                assert iss["code"] != "output_corrupt_fb2", b
                assert iss["code"] != "output_corrupt_epub", b
                assert iss["code"] != "path_mismatch", b


# ------------------------------------------------------------------ 1-3: finalize FB2


def test_stress_finalize_before_replace_new_draft_and_existing_confirmed(tmp_path):
    # (a) Первый черновик: прерывание до замены -> откат, .part убран, книга остаётся черновиком.
    p1 = tmp_path / "p1"
    s1 = _run_worker(p1, "setup_fb2_draft", {"title": "Черновик"})
    lid1 = s1["library_id"]
    _run_worker(p1, "finalize_entry", {"entry_id": lid1}, crash_point="finalize.before_replace", expect_crash=True)
    r1, r2 = _recover_twice(p1, crash_mid_recovery=False)
    e1 = _entry_by_id(r1, lid1)
    assert e1["finalized"] is False and e1["is_draft"] is True
    assert not _book_outputs(p1, ".fb2")
    _assert_integrity_clean(r1)

    # (b) Повторное сохранение поверх уже подтверждённой книги: старая версия и её хеш целы.
    p2 = tmp_path / "p2"
    s2 = _run_worker(p2, "setup_fb2_draft", {"title": "Подтверждённая", "finalize": True})
    lid2 = s2["library_id"]
    out_p = Path(s2["output_path"])
    confirmed_bytes = out_p.read_bytes()
    confirmed_sha = _sha256(out_p)

    _run_worker(
        p2,
        "finalize_entry",
        {"entry_id": lid2, "edit_replace": ["Обычный абзац номер 0", "Изменённый абзац номер 0"]},
        crash_point="finalize.before_replace",
        expect_crash=True,
    )
    assert out_p.read_bytes() == confirmed_bytes  # прежняя подтверждённая версия не тронута
    r1b, _ = _recover_twice(p2, crash_mid_recovery=False)
    e2 = _entry_by_id(r1b, lid2)
    assert out_p.read_bytes() == confirmed_bytes and _sha256(out_p) == confirmed_sha
    assert e2["output_sha256"] == confirmed_sha
    _assert_integrity_clean(r1b)


@pytest.mark.parametrize("point", ["finalize.after_replace", "finalize.after_index"])
def test_stress_finalize_after_replace_and_after_index(tmp_path, point):
    p = tmp_path / point.replace(".", "_")
    setup = _run_worker(p, "setup_fb2_draft", {"title": "Финал"})
    lid = setup["library_id"]
    _run_worker(p, "finalize_entry", {"entry_id": lid}, crash_point=point, expect_crash=True)
    assert len(_intents(p)) == 1
    out_files = _book_outputs(p, ".fb2")
    assert len(out_files) == 1
    content = out_files[0].read_bytes()
    _assert_readable_fb2(out_files[0])

    r1, r2 = _recover_twice(p, crash_mid_recovery=True)
    e1 = _entry_by_id(r1, lid)
    assert e1["finalized"] is True and not e1.get("unsaved")
    assert e1["output_sha256"] == _sha256(out_files[0])
    assert Path(e1["output_path"]).read_bytes() == content
    assert len(_book_outputs(p, ".fb2")) == 1
    assert r2["entries"][0]["updated_at"] == e1["updated_at"]
    _assert_integrity_clean(r1)


# ------------------------------------------------------------------ 4-6: native EPUB


def test_stress_native_after_draft_rolls_back_and_keeps_confirmed(tmp_path):
    # Первый раз: черновик не трогает библиотеку, .part убирается.
    p = tmp_path / "native_draft"
    setup = _run_worker(p, "setup_native_epub_draft")
    lid = setup["library_id"]
    _run_worker(p, "finalize_entry", {"entry_id": lid}, crash_point="native.after_draft", expect_crash=True)
    r1, _ = _recover_twice(p, crash_mid_recovery=False)
    e = _entry_by_id(r1, lid)
    assert e["finalized"] is False
    assert Path(setup["draft_path"]).is_file()
    assert not _book_outputs(p, ".epub")
    _assert_integrity_clean(r1)

    # Повторное сохранение поверх подтверждённого EPUB: старый EPUB цел.
    p2 = tmp_path / "native_confirmed"
    s2 = _run_worker(p2, "setup_native_epub_draft", {"finalize": True})
    lid2 = s2["library_id"]
    out_p = Path(s2["output_path"])
    old_bytes = out_p.read_bytes()
    old_sha = _sha256(out_p)
    _run_worker(
        p2,
        "finalize_entry",
        {"entry_id": lid2, "edit_replace": ["Обычный абзац.", "Обновлённый абзац."]},
        crash_point="native.after_draft",
        expect_crash=True,
    )
    assert out_p.read_bytes() == old_bytes
    r2a, _ = _recover_twice(p2, crash_mid_recovery=False)
    assert out_p.read_bytes() == old_bytes
    assert _entry_by_id(r2a, lid2)["output_sha256"] == old_sha
    _assert_integrity_clean(r2a, allow_warnings={"draft_leftover"})


@pytest.mark.parametrize("point", ["native.after_replace_epub", "native.after_draft_move"])
def test_stress_native_after_replace_epub_and_after_draft_move(tmp_path, point):
    p = tmp_path / point.replace(".", "_")
    setup = _run_worker(p, "setup_native_epub_draft")
    lid = setup["library_id"]
    _run_worker(p, "finalize_entry", {"entry_id": lid}, crash_point=point, expect_crash=True)
    assert len(_intents(p)) == 1

    r1, r2 = _recover_twice(p, crash_mid_recovery=True)
    e1 = _entry_by_id(r1, lid)
    out_p = Path(e1["output_path"])
    assert e1["finalized"] is True and not e1.get("unsaved")
    assert out_p.is_file() and _assert_readable_epub(out_p)
    assert e1["output_sha256"] == _sha256(out_p)
    assert Path(setup["work_path"]).is_file()
    assert not Path(setup["draft_path"]).exists()
    assert _entry_by_id(r2, lid)["updated_at"] == e1["updated_at"]
    _assert_integrity_clean(r1)


# ------------------------------------------------------------------ 7-8: passport (FB2 & Native EPUB)


PASSPORT_PROP = {
    "title": "Переименованная книга",
    "first_name": "Иван",
    "last_name": "Петров",
    "series": "Цикл",
    "series_no": "2",
    "exact": True,
    "author_parts": ["Иван", "", "Петров"],
    "method": "manual",
}


@pytest.mark.parametrize("kind", ["fb2", "native"])
def test_stress_passport_after_backup_keeps_old_file(tmp_path, kind):
    p = tmp_path / f"pass_bak_{kind}"
    action = "setup_fb2_draft" if kind == "fb2" else "setup_native_epub_draft"
    setup = _run_worker(p, action, {"finalize": True})
    lid = setup["library_id"]
    out_p = Path(setup["output_path"])
    old_bytes = out_p.read_bytes()
    old_sha = _sha256(out_p)

    _run_worker(
        p,
        "apply_passport",
        {"entry_id": lid, "prop": PASSPORT_PROP},
        crash_point="passport.after_backup",
        expect_crash=True,
    )
    assert out_p.read_bytes() == old_bytes
    r1, _ = _recover_twice(p, crash_mid_recovery=False)
    e = _entry_by_id(r1, lid)
    assert Path(e["output_path"]).read_bytes() == old_bytes
    assert e["output_sha256"] == old_sha
    _assert_integrity_clean(r1)


@pytest.mark.parametrize("kind", ["fb2", "native"])
def test_stress_passport_after_file_completes_relocate_and_hash(tmp_path, kind):
    p = tmp_path / f"pass_file_{kind}"
    action = "setup_fb2_draft" if kind == "fb2" else "setup_native_epub_draft"
    setup = _run_worker(p, action, {"finalize": True})
    lid = setup["library_id"]

    _run_worker(
        p,
        "apply_passport",
        {"entry_id": lid, "prop": PASSPORT_PROP},
        crash_point="passport.after_file",
        expect_crash=True,
    )
    assert len(_intents(p)) == 1
    r1, r2 = _recover_twice(p, crash_mid_recovery=True)
    e1 = _entry_by_id(r1, lid)
    out_p = Path(e1["output_path"])
    assert e1["title"] == "Переименованная книга"
    assert e1["author"] == "Иван Петров"
    assert out_p.parent.name == "Переименованная книга"
    assert out_p.is_file()
    if kind == "fb2":
        assert "Переименованная книга" in _assert_readable_fb2(out_p)
    else:
        _assert_readable_epub(out_p)
    assert e1["output_sha256"] == _sha256(out_p)
    assert _entry_by_id(r2, lid)["output_path"] == e1["output_path"]
    _assert_integrity_clean(r1)


# ------------------------------------------------------------------ 9-10: relocate


def test_stress_relocate_mid_moves_all_branches_and_after_move(tmp_path):
    # (a) Обычный перенос до rename -> roll_back, старый путь цел.
    p1 = tmp_path / "rel_plain"
    s1 = _run_worker(p1, "setup_fb2_draft", {"title": "Старое", "finalize": True})
    lid1 = s1["library_id"]
    old_out = Path(s1["output_path"])
    _run_worker(
        p1,
        "relocate_dir",
        {"entry_id": lid1, "author": "Хью Хауи", "title": "Новое"},
        crash_point="relocate.mid_moves",
        expect_crash=True,
    )
    r1, _ = _recover_twice(p1, crash_mid_recovery=False)
    e1 = _entry_by_id(r1, lid1)
    assert Path(e1["output_path"]) == old_out and old_out.is_file()
    _assert_integrity_clean(r1)

    # (b) Смена регистра (case_only): обрыв на .relocate -> roll_forward завершает перенос.
    p2 = tmp_path / "rel_case"
    s2 = _run_worker(p2, "setup_fb2_draft", {"title": "песок", "finalize": True})
    lid2 = s2["library_id"]
    _run_worker(
        p2,
        "relocate_dir",
        {"entry_id": lid2, "author": "Хью Хауи", "title": "ПЕСОК", "case_only": True},
        crash_point="relocate.mid_moves",
        expect_crash=True,
    )
    r2a, r2b = _recover_twice(p2, crash_mid_recovery=True)
    e2 = _entry_by_id(r2a, lid2)
    assert Path(e2["book_dir"]).name == "ПЕСОК"
    assert Path(e2["output_path"]).is_file()
    assert _entry_by_id(r2b, lid2)["output_path"] == e2["output_path"]
    _assert_integrity_clean(r2a)

    # (c) Общая папка (shared=True, output + backup): обрыв после 1-го файла -> 2-й допереносится.
    p3 = tmp_path / "rel_shared"
    s3 = _run_worker(p3, "setup_fb2_draft", {"title": "Общая", "finalize": True})
    lid3 = s3["library_id"]
    alien = Path(s3["output_path"]).parent / "alien.fb2"
    alien.write_text("<FictionBook/>", encoding="utf-8")
    _run_worker(
        p3,
        "relocate_dir",
        {"entry_id": lid3, "author": "Хью Хауи", "title": "Разделённая", "protected_paths": [str(alien)]},
        crash_point="relocate.mid_moves",
        expect_crash=True,
    )
    r3a, _ = _recover_twice(p3, crash_mid_recovery=True)
    e3 = _entry_by_id(r3a, lid3)
    assert alien.is_file()  # чужой файл остался на прежнем месте
    assert Path(e3["output_path"]).parent.name == "Разделённая"
    assert Path(e3["output_path"]).is_file()
    if e3.get("backup_path"):
        assert Path(e3["backup_path"]).is_file()
        assert Path(e3["backup_path"]).parent.parent.name == "Разделённая"
    _assert_integrity_clean(r3a)

    # (d) relocate.after_move при паспорте.
    p4 = tmp_path / "rel_after"
    s4 = _run_worker(p4, "setup_fb2_draft", {"title": "ДоПереноса", "finalize": True})
    lid4 = s4["library_id"]
    _run_worker(
        p4,
        "apply_passport",
        {"entry_id": lid4, "prop": PASSPORT_PROP},
        crash_point="relocate.after_move",
        expect_crash=True,
    )
    r4a, _ = _recover_twice(p4, crash_mid_recovery=True)
    e4 = _entry_by_id(r4a, lid4)
    assert Path(e4["output_path"]).parent.name == "Переименованная книга"
    assert e4["output_sha256"] == _sha256(e4["output_path"])
    _assert_integrity_clean(r4a)


# ------------------------------------------------------------------ 11: author merge


@pytest.mark.parametrize("point", ["merge.after_book_0", "merge.before_alias"])
def test_stress_merge_authors_mid_batch_and_before_alias(tmp_path, point):
    p = tmp_path / point.replace(".", "_")
    s1 = _run_worker(p, "setup_fb2_draft", {"filename": "k1.fb2", "title": "Книга 1", "first": "Stephen", "last": "King", "finalize": True})
    s2 = _run_worker(p, "setup_fb2_draft", {"filename": "k2.fb2", "title": "Книга 2", "first": "Stephen", "last": "King", "finalize": True})
    lid1, lid2 = s1["library_id"], s2["library_id"]

    _run_worker(
        p,
        "merge_authors",
        {"sources": ["Stephen King"], "into": "Стивен Кинг"},
        crash_point=point,
        expect_crash=True,
    )
    r1, r2 = _recover_twice(p, crash_mid_recovery=True)
    for lid in (lid1, lid2):
        e = _entry_by_id(r1, lid)
        assert e["author"] == "Стивен Кинг"
        assert e["output_sha256"] == _sha256(e["output_path"])
        assert "Кинг" in _assert_readable_fb2(Path(e["output_path"]))
    assert r1["aliases"]
    assert len(r1["batches"]) == 1
    assert len(r2["batches"]) == 1
    _assert_integrity_clean(r1)


def test_stress_merge_preserves_external_author_change(tmp_path):
    p = tmp_path / "merge_ext"
    s1 = _run_worker(p, "setup_fb2_draft", {"filename": "k1.fb2", "title": "Книга 1", "first": "Stephen", "last": "King", "finalize": True})
    s2 = _run_worker(p, "setup_fb2_draft", {"filename": "k2.fb2", "title": "Книга 2", "first": "Stephen", "last": "King", "finalize": True})
    lid1, lid2 = s1["library_id"], s2["library_id"]

    _run_worker(
        p,
        "merge_authors",
        {"sources": ["Stephen King"], "into": "Стивен Кинг"},
        crash_point="merge.after_book_0",
        expect_crash=True,
    )
    # Имитируем изменение автора первой (ещё не обработанной) книги до запуска восстановления.
    idx_p = p / "lib" / "library.json"
    idx_doc = json.loads(idx_p.read_text(encoding="utf-8"))
    for ent in idx_doc["entries"]:
        if ent["id"] == lid1:
            ent["author"] = "Другой Автор"
    idx_p.write_text(json.dumps(idx_doc, ensure_ascii=False, indent=1), encoding="utf-8")

    r1, r2 = _recover_twice(p, crash_mid_recovery=True)
    assert _entry_by_id(r1, lid2)["author"] == "Стивен Кинг"
    assert _entry_by_id(r1, lid1)["author"] == "Другой Автор"
    assert len(r1["batches"]) == 1 and len(r2["batches"]) == 1


# ------------------------------------------------------------------ 12-13: add_format


def test_stress_add_format_after_work_and_after_target(tmp_path):
    # (a) addformat.after_work -> roll_back удаляет сиротский work/<new_id>.fb2, исходная запись цела.
    p1 = tmp_path / "add_work"
    s1 = _run_worker(p1, "setup_fb2_draft", {"title": "Основа", "finalize": True})
    lid1 = s1["library_id"]
    orig_sha = _sha256(s1["output_path"])
    _run_worker(
        p1,
        "add_format",
        {"entry_id": lid1, "fmt": "epub"},
        crash_point="addformat.after_work",
        expect_crash=True,
    )
    r1, _ = _recover_twice(p1, crash_mid_recovery=False)
    assert len(r1["entries"]) == 1
    assert _sha256(r1["entries"][0]["output_path"]) == orig_sha
    assert not list((p1 / "Books").rglob("*.epub"))
    _assert_integrity_clean(r1)

    # (b) addformat.after_target -> roll_forward создаёт запись индекса с общим work_id.
    p2 = tmp_path / "add_target"
    s2 = _run_worker(p2, "setup_fb2_draft", {"title": "Основа", "finalize": True})
    lid2 = s2["library_id"]
    _run_worker(
        p2,
        "add_format",
        {"entry_id": lid2, "fmt": "epub"},
        crash_point="addformat.after_target",
        expect_crash=True,
    )
    r2a, r2b = _recover_twice(p2, crash_mid_recovery=True)
    assert len(r2a["entries"]) == 2 and len(r2b["entries"]) == 2
    epub_entry = next(e for e in r2a["entries"] if e["out_format"] == "epub")
    fb2_entry = next(e for e in r2a["entries"] if e["id"] == lid2)
    assert epub_entry["work_id"] == (fb2_entry.get("work_id") or fb2_entry["id"])
    assert epub_entry["output_sha256"] == _sha256(epub_entry["output_path"])
    _assert_readable_epub(Path(epub_entry["output_path"]))
    _assert_integrity_clean(r2a)


# ------------------------------------------------------------------ 14: preserve_version_outputs


def test_stress_version_before_and_after_publish(tmp_path):
    p1 = tmp_path / "ver_before"
    _run_worker(
        p1,
        "version_output",
        {"create_existing": True},
        crash_point="version.before_publish",
        expect_crash=True,
    )
    existing = p1 / "adjacent" / "book_fixed.fb2"
    old_bytes = existing.read_bytes()
    assert not (p1 / "adjacent" / "book_fixed (2).fb2").exists()
    assert existing.read_bytes() == old_bytes

    p2 = tmp_path / "ver_after"
    _run_worker(
        p2,
        "version_output",
        {"create_existing": True},
        crash_point="version.after_publish",
        expect_crash=True,
    )
    v1 = p2 / "adjacent" / "book_fixed.fb2"
    v2 = p2 / "adjacent" / "book_fixed (2).fb2"
    assert v1.is_file() and v2.is_file()
    _assert_readable_fb2(v2)


# ------------------------------------------------------------------ 15: convert.after_unlink


@pytest.mark.parametrize("pair", [("fb2", "epub"), ("epub", "fb2")])
def test_stress_convert_after_unlink(tmp_path, pair):
    start_fmt, target_fmt = pair
    p = tmp_path / f"conv_{start_fmt}_{target_fmt}"
    s = _run_worker(
        p,
        "setup_fb2_draft",
        {"title": "Конверт", "finalize": True, "settings": {"output_format": start_fmt}},
    )
    lid = s["library_id"]
    old_out = Path(s["output_path"])
    assert old_out.suffix.lower() == f".{start_fmt}"

    _run_worker(
        p,
        "convert_format",
        {"entry_id": lid, "fmt": target_fmt},
        crash_point="convert.after_unlink",
        expect_crash=True,
    )
    assert not old_out.exists()
    r1, _ = _recover_twice(p, crash_mid_recovery=True)
    e = _entry_by_id(r1, lid)
    new_out = Path(e["output_path"])
    assert e["out_format"] == target_fmt and new_out.suffix.lower() == f".{target_fmt}"
    assert new_out.is_file() and e["output_sha256"] == _sha256(new_out)
    if target_fmt == "epub":
        _assert_readable_epub(new_out)
    else:
        _assert_readable_fb2(new_out)
    _assert_integrity_clean(r1)


# ------------------------------------------------------------------ 16: recovery.mid_action x3 -> conflict


def test_stress_recovery_mid_action_escalates_to_conflict_after_3_attempts(tmp_path):
    p = tmp_path / "mid_3x"
    setup = _run_worker(p, "setup_fb2_draft", {"title": "ПовторныйСбой"})
    lid = setup["library_id"]
    _run_worker(p, "finalize_entry", {"entry_id": lid}, crash_point="finalize.after_replace", expect_crash=True)
    out_files = _book_outputs(p, ".fb2")
    assert len(out_files) == 1
    out_bytes = out_files[0].read_bytes()

    for _ in range(MAX_RETRIES):
        _run_worker(p, "recover", crash_point="recovery.mid_action", expect_crash=True)

    r_conf = _run_worker(p, "recover")
    assert len(r_conf["conflicts"]) == 1
    assert out_files[0].read_bytes() == out_bytes  # файл не потерян и не удалён
    resolved = _run_worker(p, "resolve_conflict", {"op_id": r_conf["conflicts"][0]["op_id"], "choice": "keep_disk"})
    assert resolved["conflicts"] == []
    r_after, _ = _recover_twice(p, crash_mid_recovery=False)
    assert out_files[0].read_bytes() == out_bytes
    assert _entry_by_id(r_after, lid)["output_sha256"] == _sha256(out_files[0])


# ------------------------------------------------------------------ 17: batch finalize_all_ready


def test_stress_batch_finalize_crash_on_second_book(tmp_path):
    p = tmp_path / "batch_fin"
    # list_entries() отдаёт новые записи первыми: s1 (FB2) создаётся позже, чтобы финализироваться первым,
    # а s2 (Native EPUB) шёл вторым и оборвался на native.after_replace_epub.
    s2 = _run_worker(p, "setup_native_epub_draft", {"filename": "b2.epub"})
    s1 = _run_worker(p, "setup_fb2_draft", {"filename": "b1.fb2", "title": "Первая"})
    lid1, lid2 = s1["library_id"], s2["library_id"]

    _run_worker(p, "batch_finalize", crash_point="native.after_replace_epub", expect_crash=True)
    r1, _ = _recover_twice(p, crash_mid_recovery=True)
    e1, e2 = _entry_by_id(r1, lid1), _entry_by_id(r1, lid2)
    assert e1["finalized"] is True and e2["finalized"] is True
    assert e1["output_sha256"] == _sha256(e1["output_path"])
    assert e2["output_sha256"] == _sha256(e2["output_path"])
    _assert_readable_fb2(Path(e1["output_path"]))
    _assert_readable_epub(Path(e2["output_path"]))
    _assert_integrity_clean(r1)


# ------------------------------------------------------------------ 18: ENOSPC, lock, unavailable, damaged index


def test_stress_enospc_precheck_and_mid_write_keep_confirmed_file(tmp_path):
    p = tmp_path / "enospc"
    setup = _run_worker(p, "setup_fb2_draft", {"title": "Место", "finalize": True})
    lid = setup["library_id"]
    out_p = Path(setup["output_path"])
    confirmed_bytes = out_p.read_bytes()
    confirmed_sha = _sha256(out_p)

    # (a) Предпроверка места блокирует запись до начала.
    res_pre = _run_worker(
        p,
        "fault_op",
        {
            "fault": "enospc_precheck",
            "op": "finalize_entry",
            "op_payload": {"entry_id": lid, "edit_replace": ["Обычный абзац номер 0", "Правка 1"]},
        },
    )
    assert res_pre["ok"] is False and res_pre["result"]["code"] == "no_space"
    assert out_p.read_bytes() == confirmed_bytes

    # (b) Реальный ENOSPC посередине записи (.part): .part удалён, прежний файл цел.
    res_mid = _run_worker(
        p,
        "fault_op",
        {
            "fault": "enospc_mid_write",
            "fail_on_call": 1,
            "op": "finalize_entry",
            "op_payload": {"entry_id": lid, "edit_replace": ["Обычный абзац номер 0", "Правка 2"]},
        },
    )
    assert res_mid["ok"] is False and res_mid["result"]["code"] == "no_space"
    assert out_p.read_bytes() == confirmed_bytes
    assert _parts(p) == []

    # После освобождения места повторное сохранение проходит успешно.
    res_ok = _run_worker(
        p,
        "finalize_entry",
        {"entry_id": lid, "edit_replace": ["Обычный абзац номер 0", "Успешная правка"]},
    )
    assert res_ok["ok"] is True
    assert "Успешная правка" in _assert_readable_fb2(out_p)
    assert _sha256(out_p) != confirmed_sha
    r1, _ = _recover_twice(p, crash_mid_recovery=False)
    _assert_integrity_clean(r1)


def test_stress_file_lock_and_permission_error_preserve_confirmed_file(tmp_path):
    p = tmp_path / "locked"
    setup = _run_worker(p, "setup_fb2_draft", {"title": "Блок", "finalize": True})
    lid = setup["library_id"]
    out_p = Path(setup["output_path"])
    confirmed_bytes = out_p.read_bytes()
    confirmed_sha = _sha256(out_p)

    # (a) Инжекция PermissionError при замене.
    res_perm = _run_worker(
        p,
        "fault_op",
        {
            "fault": "permission_error",
            "op": "finalize_entry",
            "op_payload": {"entry_id": lid, "edit_replace": ["Обычный абзац номер 0", "НеДолжноЗаписаться"]},
        },
    )
    assert res_perm["ok"] is False
    assert out_p.read_bytes() == confirmed_bytes
    assert _parts(p) == []

    # (b) На Windows — реальная блокировка открытым файлом в родительском процессе
    # (открытый без FILE_SHARE_DELETE дескриптор даёт WinError 32 при os.replace).
    if os.name == "nt":
        with open(out_p, "rb"):
            res_real = _run_worker(
                p,
                "finalize_entry",
                {"entry_id": lid, "edit_replace": ["Обычный абзац номер 0", "Заблокировано"]},
            )
            assert res_real["ok"] is False
            assert out_p.read_bytes() == confirmed_bytes

    r1, _ = _recover_twice(p, crash_mid_recovery=False)
    assert out_p.read_bytes() == confirmed_bytes
    assert _entry_by_id(r1, lid)["output_sha256"] == confirmed_sha


def test_stress_unavailable_path_defers_then_completes_on_return(tmp_path):
    p = tmp_path / "unavail"
    setup = _run_worker(p, "setup_fb2_draft", {"title": "Сеть"})
    lid = setup["library_id"]
    _run_worker(p, "finalize_entry", {"entry_id": lid}, crash_point="finalize.after_replace", expect_crash=True)
    out_files = _book_outputs(p, ".fb2")
    assert len(out_files) == 1

    # Во время недоступности пути восстановление откладывает намерение и не теряет его.
    r_def = _run_worker(p, "recover", {"simulate_unavailable_paths": [str(out_files[0])]})
    assert r_def["recovery_status"]["report"]["deferred"] == 1
    assert len(_intents(p)) == 1
    assert _entry_by_id(r_def, lid)["finalized"] is False

    # После возврата пути восстановление накатывается и закрывается.
    r1, _ = _recover_twice(p, crash_mid_recovery=True)
    e = _entry_by_id(r1, lid)
    assert e["finalized"] is True and e["output_sha256"] == _sha256(out_files[0])
    _assert_integrity_clean(r1)

    # Отказ при недоступном томе во время записи не портит подтверждённый файл.
    confirmed_bytes = out_files[0].read_bytes()
    res_unavail = _run_worker(
        p,
        "fault_op",
        {
            "fault": "unavailable_vol",
            "unavailable_prefix": "books",
            "op": "finalize_entry",
            "op_payload": {"entry_id": lid, "edit_replace": ["Обычный абзац номер 0", "НеЗапишется"]},
        },
    )
    assert res_unavail["ok"] is False and res_unavail["result"]["code"] == "volume_unavailable"
    assert out_files[0].read_bytes() == confirmed_bytes


def test_stress_damaged_index_recovery_from_prev_sessions_and_write_refusal(tmp_path):
    # (a) Восстановление из .prev при битом library.json.
    p1 = tmp_path / "idx_prev"
    s1 = _run_worker(p1, "setup_fb2_draft", {"filename": "a.fb2", "title": "Книга А", "finalize": True})
    s2 = _run_worker(p1, "setup_fb2_draft", {"filename": "b.fb2", "title": "Книга Б"})
    lib_dir = p1 / "lib"
    assert (lib_dir / "library.json.prev").is_file()
    (lib_dir / "library.json").write_text("{corrupted", encoding="utf-8")

    r1, r2 = _recover_twice(p1, crash_mid_recovery=False)
    ids = {e["id"] for e in r1["entries"]}
    assert s1["library_id"] in ids
    assert len(list(lib_dir.glob("library.corrupt-*.json"))) == 1
    assert r2["entries"] == r1["entries"]

    # (b) Без .prev: сборка из sessions + work, файлы книг не тронуты.
    p2 = tmp_path / "idx_sess"
    s3 = _run_worker(p2, "setup_fb2_draft", {"filename": "c.fb2", "title": "Книга В", "finalize": True})
    out_bytes = Path(s3["output_path"]).read_bytes()
    lib_dir2 = p2 / "lib"
    (lib_dir2 / "library.json.prev").unlink(missing_ok=True)
    (lib_dir2 / "library.json").write_text("not-json", encoding="utf-8")
    r2a, _ = _recover_twice(p2, crash_mid_recovery=False)
    assert any(e["id"] == s3["library_id"] and e["recovered_from"] == "session" for e in r2a["entries"])
    assert Path(s3["output_path"]).read_bytes() == out_bytes

    # (c) Пока индекс повреждён и не восстановлен, запись отклоняется без затирания файла.
    p3 = tmp_path / "idx_refuse"
    _run_worker(p3, "setup_fb2_draft", {"filename": "d.fb2", "title": "Книга Г", "finalize": True})
    idx3 = p3 / "lib" / "library.json"
    idx3.write_text("{broken", encoding="utf-8")
    res_ref = _run_worker(p3, "corrupt_index_write_refused")
    assert res_ref["refused"] is True
    assert idx3.read_text(encoding="utf-8") == "{broken"
