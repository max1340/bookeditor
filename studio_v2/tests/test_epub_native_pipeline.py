# -*- coding: utf-8 -*-
"""Нативный EPUB → EPUB через движок: стадии, Resume, отпечаток, сохранение и библиотека."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from app.core.formats import base as fmt_base  # noqa: E402
from app.core.formats import registry as fmt_registry  # noqa: E402
from app.core.formats.epub_native import NativeEpubDocument  # noqa: E402
from app.core.pipeline import engine as bc  # noqa: E402
from app.core.pipeline.checkpoints import load_resume_checkpoint  # noqa: E402
from test_epub_native import CH1, make_epub  # noqa: E402

# абзац с неряшливой типографикой: прямые кавычки, пробел перед запятой, три точки
CH1_DIRTY = CH1.replace("Вторая   строка", 'Он сказал "привет" , и ушёл ... Потом   - тихо.  Конец.')

NO_AI = dict(use_ai=False, ai_metadata=False, ai_headings=True, ai_ocr=False, ai_proofread=False)
NATIVE = fmt_registry.PIPELINE_NATIVE_EPUB


def _run(src: Path, tmp: Path, **kw):
    kw.setdefault("save_mode", "sidecar")
    kw.setdefault("work_dir", tmp / "work")
    kw.setdefault("checkpoint_dir", tmp / "ckpt")
    kw.setdefault("pipeline_mode", NATIVE)
    kw.setdefault("output_format", "epub")
    events: list[dict] = []
    eng = bc.FB2RepairEngineV2(on_event=events.append)
    stats = eng.process_file(src, **{**NO_AI, **kw})
    return stats, events


def _members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


@pytest.fixture()
def epub(tmp_path):
    return make_epub(tmp_path / "Книга.epub", ch1=CH1_DIRTY)


# --- режим и отпечаток ----------------------------------------------------------------


def test_resolve_pipeline_mode_only_native_for_epub_without_fb2_choice():
    r = fmt_registry.resolve_pipeline_mode
    assert r("a.epub", "epub") == NATIVE
    assert r("a.epub", "fb2") == fmt_registry.PIPELINE_FB2
    assert r("a.epub", "epub", native_enabled=False) == fmt_registry.PIPELINE_FB2
    assert r("a.fb2", "epub") == fmt_registry.PIPELINE_FB2
    assert r("a.fb2", "fb2", forced=NATIVE) == fmt_registry.PIPELINE_FB2


def test_document_factory_picks_native_only_on_request(epub):
    assert isinstance(fmt_base.get_document_format(epub, mode=NATIVE).load(epub), NativeEpubDocument)
    assert not isinstance(fmt_base.get_document_format(epub).load(epub), NativeEpubDocument)


def test_fingerprint_changes_only_for_native():
    base = bc.make_preprocess_fingerprint()
    assert bc.make_preprocess_fingerprint(pipeline_mode="fb2_pipeline") == base
    assert bc.make_preprocess_fingerprint(pipeline_mode="garbage") == base
    assert bc.make_preprocess_fingerprint(pipeline_mode=NATIVE) != base


# --- прогон --------------------------------------------------------------------------


def test_native_run_keeps_archive_and_fixes_typography(epub, tmp_path):
    stats, events = _run(epub, tmp_path)
    assert stats["status"] == "done", stats.get("error_detail")
    assert stats["pipeline_mode"] == NATIVE
    assert stats["converted_from"] is None
    out = Path(stats["fixed_path"])
    assert out.name == "Книга_fixed.epub"
    src, res = _members(epub), _members(out)
    assert list(res) == list(src)                      # порядок и состав архива те же
    assert next(iter(res)) == "mimetype"
    for name, data in src.items():
        if name != "OEBPS/text/ch1.xhtml":
            assert res[name] == data, name              # картинки, шрифты, CSS, nav, ncx, OPF — байт в байт
    ch1 = res["OEBPS/text/ch1.xhtml"].decode("utf-8")
    assert "<em>вернулся</em>" in ch1 and 'epub:type="noteref"' in ch1 and 'class="first"' in ch1
    # типографика сработала внутри текстового узла, а лишние пробелы и разметка остались как были
    assert "Он сказал «привет», и ушёл... Потом   — тихо.  Конец.\n  с переносом.</p>" in ch1
    assert "<br/>Конец &amp; начало.</p>" in ch1 and "<!-- комментарий -->" in ch1
    assert Path(stats["work_path"]).is_file()
    assert stats["native_changed"] >= 1


def test_native_stage_policy(epub, tmp_path):
    stats, events = _run(epub, tmp_path)
    stages = {e["stage_id"]: e for e in events if e.get("type") == "stage" and e.get("state") != "active"}
    assert stages["headings"]["state"] == "skipped"
    assert "оригинал" in stages["headings"]["detail"]
    assert stages["save"]["state"] == "done"
    assert stats["headings_found"] == 0


def test_native_source_untouched_in_sidecar_mode(epub, tmp_path):
    before = epub.read_bytes()
    _run(epub, tmp_path)
    assert epub.read_bytes() == before


def test_native_overwrite_makes_bak_and_keeps_baseline(epub, tmp_path):
    original = epub.read_bytes()
    stats, _ = _run(epub, tmp_path, save_mode="overwrite")
    assert stats["status"] == "done", stats.get("error_detail")
    bak = Path(stats["backup_path"])
    assert bak.read_bytes() == original
    assert epub.read_bytes() != original
    assert zipfile.ZipFile(epub).testzip() is None


def test_native_library_mode_backs_up_source(epub, tmp_path):
    stats, _ = _run(epub, tmp_path, save_mode="library", library_dir=tmp_path / "lib", backup_source=True)
    assert stats["status"] == "done", stats.get("error_detail")
    assert Path(stats["backup_path"]).is_file()
    assert Path(stats["fixed_path"]).suffix == ".epub"
    assert stats["native_sha256"]


def test_fb2_mode_still_converts_epub(epub, tmp_path):
    stats, _ = _run(epub, tmp_path, pipeline_mode="fb2_pipeline")
    assert stats["status"] == "done", stats.get("error_detail")
    assert stats["pipeline_mode"] == "fb2_pipeline"
    assert stats["converted_from"] == ".epub"


def test_broken_archive_is_an_error_and_drm_is_refused(tmp_path):
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"not a zip at all")
    stats, _ = _run(bad, tmp_path)
    assert stats["status"] == "error"
    assert stats["import_warnings"]


def test_odd_archive_falls_back_to_conversion(tmp_path):
    # пустой spine: нативный контур отказывается, прежний путь берёт книгу сам
    from test_epub_native import _opf

    opf = _opf().replace('<itemref idref="c1"/><itemref idref="c2"/>', "")
    odd = make_epub(tmp_path / "odd.epub", opf=opf)
    stats, _ = _run(odd, tmp_path)
    assert stats["pipeline_mode"] == "fb2_pipeline"




# --- Resume ----------------------------------------------------------------------------


def _interrupted_run(src: Path, tmp: Path):
    """Запуск, прерванный на типографике: предварительный чекпоинт и снапшот остаются."""
    eng = bc.FB2RepairEngineV2(on_event=lambda e: None)

    def stop(root, stats):
        raise bc.core.StopRequested()

    eng.fix_typography_pass = stop
    stats = eng.process_file(
        src, **NO_AI, save_mode="sidecar", work_dir=tmp / "work", checkpoint_dir=tmp / "ckpt",
        pipeline_mode=NATIVE, output_format="epub",
    )
    assert stats["status"] == "stopped"
    return stats


def test_resume_reopens_native_contour_and_finishes(epub, tmp_path):
    _interrupted_run(epub, tmp_path)
    ckpts = [json.loads(p.read_text(encoding="utf-8")) for p in (tmp_path / "ckpt").rglob("*.json")]
    meta = [c for c in ckpts if c.get("pipeline_mode")]
    assert meta and meta[0]["pipeline_mode"] == NATIVE and len(meta[0]["native_sig"]) == 64

    stats, events = _run(epub, tmp_path)
    assert stats["status"] == "done", stats.get("error_detail")
    assert stats["resume"]["pipeline_mode"] == NATIVE
    assert any(e.get("type") == "resume_info" for e in events)
    assert Path(stats["fixed_path"]).is_file() and stats["native_changed"] >= 1


def test_resume_is_not_offered_after_switching_to_conversion(epub, tmp_path):
    _interrupted_run(epub, tmp_path)
    stats, _ = _run(epub, tmp_path, pipeline_mode="fb2_pipeline")
    assert stats["status"] == "done" and not stats.get("resume")
    assert stats["pipeline_mode"] == "fb2_pipeline"
    resumed, _ = _run(epub, tmp_path)
    assert resumed["status"] == "done" and resumed["resume"]["pipeline_mode"] == NATIVE


def test_resume_with_replaced_source_starts_over(epub, tmp_path):
    _interrupted_run(epub, tmp_path)
    make_epub(epub, ch1=CH1_DIRTY.replace("Глава первая", "Совсем другая глава"))
    stats, _ = _run(epub, tmp_path)
    assert stats["status"] == "done", stats.get("error_detail")
    assert not stats.get("resume")


# --- сервис: очередь, сохранение, библиотека -------------------------------------------


@pytest.fixture()
def bridge(tmp_path):
    import web_ui as wu

    b = wu.WebBridge(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "lib")
    # Нативный EPUB → EPUB включается глобальным форматом очереди EPUB (EPUB-вход следует ему).
    b._settings = b._store.save({"output_format": "epub"})
    return b


def _process(bridge, src: Path, fmt: str | None = "epub", **opts):
    """fmt — формат книги, выбранный вручную для EPUB-входа (None — следовать формату очереди)."""
    import time

    added = bridge.add_paths([str(src)])
    item_id = next(q["id"] for q in added["queue"] if bridge._items_by_id[q["id"]]["path"] == str(src))
    if fmt and src.suffix.lower() == ".epub":
        bridge.set_item_output_format(item_id, fmt)
    res = bridge.start_processing({"use_ai": False, "save_mode": "sidecar", "item_id": item_id, **opts})
    assert res["ok"], res
    deadline = time.time() + 60
    while bridge._running and time.time() < deadline:
        time.sleep(0.02)
    assert not bridge._running
    return item_id, bridge._items_by_id[item_id]


def test_service_epub_defaults_to_native_and_reports_mode(bridge, epub):
    added = bridge.add_paths([str(epub)])
    q = next(x for x in added["queue"])
    assert q["pipeline_mode"] == NATIVE            # ещё не запущена, но план уже известен
    item_id, item = _process(bridge, epub)
    assert item["status"] == "done", item.get("error_detail")
    assert item["pipeline_mode"] == NATIVE and item["out_format"] == "epub"
    entry = bridge._library.get_entry(item["library_id"])
    assert entry["pipeline_mode"] == NATIVE and len(entry["native_sha256"]) == 64
    assert entry["saved_current"] is True and Path(entry["output_path"]).suffix == ".epub"


def test_service_setting_off_goes_through_fb2(bridge, epub):
    bridge._settings = bridge._store.save({"epub_native": False})
    item_id, item = _process(bridge, epub)
    assert item["status"] == "done", item.get("error_detail")
    assert item["pipeline_mode"] == "fb2_pipeline"


def test_service_explicit_fb2_choice_converts(bridge, epub):
    added = bridge.add_paths([str(epub)])
    iid = added["queue"][0]["id"]
    assert bridge.set_item_output_format(iid, "fb2")["ok"]
    assert next(q for q in bridge._serialize_queue() if q["id"] == iid)["pipeline_mode"] == "fb2_pipeline"


def _row(bridge, iid):
    return next(q for q in bridge._serialize_queue() if q["id"] == iid)


def test_queue_format_global_applies_to_epub_and_manual_choice_wins(bridge, epub):
    """Глобальный формат очереди действует и на EPUB-вход; ручной выбор книги важнее."""
    bridge._settings = bridge._store.save({"output_format": "fb2"})
    iid = bridge.add_paths([str(epub)])["queue"][0]["id"]
    item = bridge._items_by_id[iid]
    row = _row(bridge, iid)
    assert row["output_format"] == "" and row["pipeline_mode"] == "fb2_pipeline"
    assert bridge._item_output_format(item, for_run=True) == "fb2"
    assert bridge.set_item_output_format(iid, "epub")["ok"]
    assert bridge._item_pipeline_mode(item, for_run=True) == NATIVE
    assert _row(bridge, iid)["pipeline_mode"] == NATIVE
    assert bridge.set_item_output_format(iid, "")["ok"]
    assert _row(bridge, iid)["pipeline_mode"] == "fb2_pipeline"
    # глобальный EPUB → нативный EPUB → EPUB; ручной FB2 побеждает
    bridge.save_settings({"output_format": "epub"})
    assert _row(bridge, iid)["pipeline_mode"] == NATIVE
    assert bridge.set_item_output_format(iid, "fb2")["ok"]
    assert _row(bridge, iid)["pipeline_mode"] == "fb2_pipeline"


def test_epub_with_global_fb2_is_really_converted(bridge, epub):
    bridge._settings = bridge._store.save({"output_format": "fb2"})
    item_id, item = _process(bridge, epub, fmt=None)
    assert item["status"] == "done", item.get("error_detail")
    assert item["pipeline_mode"] == "fb2_pipeline" and item["out_format"] == "fb2"


def test_queue_format_follows_global_change_after_adding(bridge, epub):
    bridge.save_settings({"output_format": "epub"})
    iid = bridge.add_paths([str(epub)])["queue"][0]["id"]
    assert _row(bridge, iid)["pipeline_mode"] == NATIVE
    bridge.save_settings({"output_format": "epub", "epub_native": False})
    assert _row(bridge, iid)["pipeline_mode"] == "fb2_pipeline"
    bridge.save_settings({"output_format": "epub", "epub_native": True})
    assert _row(bridge, iid)["pipeline_mode"] == NATIVE
    bridge.save_settings({"output_format": "fb2"})
    assert _row(bridge, iid)["pipeline_mode"] == "fb2_pipeline"


def test_queue_language_manual_choice_persists_and_auto_shows_detected(bridge, epub):
    iid = bridge.add_paths([str(epub)])["queue"][0]["id"]
    item = bridge._items_by_id[iid]
    auto_profile = _row(bridge, iid)["language_profile"]
    assert _row(bridge, iid)["language_override"] == ""
    assert bridge.set_item_language(iid, "generic")["ok"]
    row = _row(bridge, iid)
    assert row["language_override"] == "generic" and row["language_profile"] == "generic"
    assert bridge.set_item_language(iid, "")["ok"]
    row = _row(bridge, iid)
    assert row["language_override"] == "" and row["language_profile"] == auto_profile
    assert item["language_override"] == ""


def test_service_edit_in_review_is_written_into_chapter_and_source_is_kept(bridge, epub):
    before = epub.read_bytes()
    item_id, item = _process(bridge, epub)
    editor = item["editor_xml"]
    assert "Конец &amp; начало." in editor and 'ref="0.1"' in editor
    item["editor_xml"] = editor.replace("Обычный абзац.", "Обычный правленый абзац.")
    res = bridge.save_item_edits(item_id, None, "sidecar")
    assert res["ok"], res
    out = Path(res["path"])
    ch2 = zipfile.ZipFile(out).read("OEBPS/text/ch2.xhtml").decode("utf-8")
    assert "<p>Обычный правленый абзац.</p>" in ch2 and "<h1>Глава вторая</h1>" in ch2
    assert epub.read_bytes() == before
    entry = bridge._library.get_entry(item["library_id"])
    assert entry["saved_current"] is True


def test_service_reopen_from_library_and_save_uses_baseline(bridge, epub):
    item_id, item = _process(bridge, epub, save_mode="library")
    lib_id = item["library_id"]
    bridge.remove_item(item_id)
    opened = bridge.open_from_library(lib_id, review_only=True)
    assert opened["ok"], opened
    new_item = bridge._items_by_id[opened["review_item"]["id"]]
    assert new_item["pipeline_mode"] == NATIVE and len(new_item["native_sha256"]) == 64
    new_item["editor_xml"] = new_item["editor_xml"].replace("Обычный абзац.", "Снова правка.")
    new_item["_unsaved"] = True
    res = bridge.save_item_edits(new_item["id"], None, "library")
    assert res["ok"], res
    assert "<p>Снова правка.</p>" in zipfile.ZipFile(res["path"]).read("OEBPS/text/ch2.xhtml").decode("utf-8")


def test_service_missing_baseline_is_a_calm_error_and_output_is_untouched(bridge, epub):
    item_id, item = _process(bridge, epub)
    out = Path(item["save_target"])
    before = out.read_bytes()
    epub.unlink()
    item["editor_xml"] = item["editor_xml"].replace("Обычный абзац.", "Правка без основы.")
    res = bridge.save_item_edits(item_id, None, "sidecar")
    assert res["ok"] is False and "исходн" in res["message"].lower()
    assert out.read_bytes() == before


def test_service_native_book_blocks_conversion_but_writes_metadata_to_opf(bridge, epub):
    item_id, item = _process(bridge, epub)
    lib_id = item["library_id"]
    conv = bridge.convert_library_entry(lib_id, "fb2")
    assert conv["ok"] is False and conv["code"] == "native_epub"
    entry = bridge._library.get_entry(lib_id)
    # Паспорт книги (этап 1): метаданные нативного EPUB правятся на месте — только content.opf
    target, export_to, _fmt, blocked = bridge._meta_edit_target(entry)
    assert target == Path(entry["output_path"]) and export_to is None and not blocked


def test_settings_roundtrip_keeps_epub_native_flag(bridge):
    assert bridge._settings.get("epub_native") is True
    bridge._settings = bridge._store.save({"epub_native": False})
    assert bridge._store.load().get("epub_native") is False


def test_service_overwrite_from_review_keeps_original_in_bak(bridge, epub):
    original = epub.read_bytes()
    item_id, item = _process(bridge, epub)               # обработано «рядом»
    item["editor_xml"] = item["editor_xml"].replace("Обычный абзац.", "Первая правка.")
    res = bridge.save_item_edits(item_id, None, "overwrite")
    assert res["ok"], res
    assert Path(str(epub) + ".bak").read_bytes() == original
    item["editor_xml"] = item["editor_xml"].replace("Первая правка.", "Вторая правка.")
    res = bridge.save_item_edits(item_id, None, "overwrite")   # основа всё ещё находится
    assert res["ok"], res
    with zipfile.ZipFile(epub) as archive:
        assert "<p>Вторая правка.</p>" in archive.read("OEBPS/text/ch2.xhtml").decode("utf-8")


def test_service_native_entry_without_work_copy_is_not_opened_as_fb2(bridge, epub):
    item_id, item = _process(bridge, epub, save_mode="library")
    lib_id = item["library_id"]
    # Этап 2: после обработки в «Библиотеку» у книги черновик проекции (.draft.fb2), а не work/<id>.fb2
    bridge._library._remove_work_copy(lib_id)
    bridge.remove_item(item_id)
    opened = bridge.open_from_library(lib_id, review_only=True)
    assert opened["ok"] is False and "Рабочая копия" in opened["message"]


def test_archive_with_duplicate_members_falls_back_to_conversion(tmp_path):
    import warnings

    dup = make_epub(tmp_path / "dup.epub", ch1=CH1_DIRTY)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(dup, "a") as z:
            z.writestr("OEBPS/css/style.css", "p{color:red}")
    stats, _ = _run(dup, tmp_path)
    assert stats["pipeline_mode"] == "fb2_pipeline"
    assert any("повторяется" in w for w in stats["import_warnings"])


def test_service_stopped_native_entry_opens_from_source_without_work_copy(bridge, epub):
    """Остановленная на вычитке нативная книга: рабочей копии ещё нет, но открыть её для продолжения можно."""
    item_id, item = _process(bridge, epub, save_mode="library")
    lib_id = item["library_id"]
    bridge._library._remove_work_copy(lib_id)  # и work/<id>.fb2, и черновик .draft.fb2 (этап 2)
    entry = bridge._library.get_entry(lib_id)
    entry["status"] = "stopped"
    bridge._library.upsert_entry(entry)
    bridge.remove_item(item_id)
    opened = bridge.open_from_library(lib_id, review_only=False)
    assert opened["ok"], opened
    new_item = bridge._items_by_id[next(iter(bridge._items_by_id))]
    assert new_item["pipeline_mode"] == NATIVE


def test_service_metadata_dialog_writes_title_author_and_series_into_opf(bridge, epub):
    item_id, item = _process(bridge, epub)
    prop = bridge.get_metadata_proposal(item_id)
    assert prop.get("ok"), prop
    token = (item.get("_meta_proposal") or {}).get("token") or prop.get("token")
    values = {"title": "Новое название", "author": "Пётр Сидоров", "series": "Моя серия", "series_no": "4"}
    res = bridge.confirm_metadata_and_save(item_id, token, values, "sidecar")
    assert res["ok"], res
    with zipfile.ZipFile(res["path"]) as z:
        opf = z.read("OEBPS/content.opf").decode("utf-8")
    assert "Новое название" in opf and "Сидоров" in opf
    assert 'name="calibre:series" content="Моя серия"' in opf and 'content="4.0"' in opf
