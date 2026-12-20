# -*- coding: utf-8 -*-
"""Тесты Resume при смене режима, миграции старых ключей и прерывании батчей (пункт H)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (1, 0)]

from app.core.formats import registry as fmt_registry
from app.core.formats.epub_native import document as native_doc_mod, projection as native_proj_mod
from app.core.pipeline import checkpoints as bc, engine as eng_mod
from app.server.state import StudioService
from test_epub_native import make_epub


def _big_epub(tmp_path: Path, name: str = "big_ai.epub", paras: int = 26) -> Path:
    body = "".join(f"<p>Предложение номер {i} с обычным текстом для корректуры.</p>" for i in range(paras))
    return make_epub(
        tmp_path / name,
        ch1=f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body>{body}</body></html>',
        ch2='<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body/></html>',
    )


def _fake_client(calls: list, *, stop_on_call: int | None = None, eng_ref: list | None = None):
    class _Completions:
        @staticmethod
        def create(**kw):
            calls.append(len(calls))
            if stop_on_call is not None and len(calls) >= stop_on_call and eng_ref:
                eng_ref[0].stop_event.set()
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"edits": []})))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    return SimpleNamespace(
        chat=SimpleNamespace(completions=_Completions()),
        models=SimpleNamespace(list=lambda: [SimpleNamespace(id="gpt-4o-mini")]),
    )


def test_fake_ai_interrupted_at_batch_2_of_13_resumes_from_batch_2(tmp_path, monkeypatch):
    epub = _big_epub(tmp_path, paras=26)
    ckpt_dir = tmp_path / "ckpts"
    ckpt_dir.mkdir()

    calls = []
    eng_ref = []
    monkeypatch.setattr(
        eng_mod.FB2RepairEngineV2,
        "make_client",
        lambda self, *a, **kw: _fake_client(
            calls,
            stop_on_call=2 if not getattr(self, "_allow_finish", False) else None,
            eng_ref=[self],
        ),
    )

    common = dict(
        fix_encoding=True,
        fix_structure=True,
        fix_typography=False,
        ai_metadata=False,
        ai_headings=False,
        ai_ocr=False,
        use_ai=True,
        ai_proofread=True,
        api_key="test-key",
        model="gpt-4o-mini",
        proofread_mode="full",
        batch_size=2,
        checkpoint_dir=ckpt_dir,
        output_format="epub",
        pipeline_mode=fmt_registry.PIPELINE_NATIVE_EPUB,
        library_dir=tmp_path / "lib",
    )

    eng1 = eng_mod.FB2RepairEngineV2()
    res1 = eng1.process_file(epub, **common)
    assert res1["status"] == "stopped"
    assert len(calls) == 2

    info = bc.get_proofread_checkpoint_info(epub, checkpoint_dir=ckpt_dir, pipeline_mode="native_epub")
    assert info is not None
    assert info["completed_batches"] == 2
    assert info["total_batches"] == 13

    calls.clear()
    eng2 = eng_mod.FB2RepairEngineV2()
    eng2._allow_finish = True
    res2 = eng2.process_file(epub, **common)
    assert res2["status"] == "done"
    # Продолжилось после 2-й порции (осталось 11 из 13)
    assert len(calls) == 11


def test_legacy_unseparated_native_checkpoint_migrated_safely(tmp_path, monkeypatch):
    epub = _big_epub(tmp_path, name="legacy_native.epub", paras=6)
    ckpt_dir = tmp_path / "ckpts"
    ckpt_dir.mkdir()

    mode_norm = "full"
    preset_sig = bc.make_checkpoint_preset_sig(mode_norm, 2, concurrency=1)
    fp = eng_mod.make_preprocess_fingerprint(
        fix_encoding=True,
        fix_structure=True,
        fix_typography=False,
        ai_metadata=False,
        ai_headings=False,
        ai_ocr=False,
        proofread_mode=mode_norm,
        batch_size=2,
        fast_no_think=True,
        use_ai=True,
        model="gpt-4o-mini",
        pipeline_mode=fmt_registry.PIPELINE_NATIVE_EPUB,
    )
    doc = native_doc_mod.NativeEpubDocument.load(epub)
    legacy_payload = {
        "proofread_mode": mode_norm,
        "preset_sig": preset_sig,
        "preprocess_fingerprint": fp,
        "pipeline_mode": fmt_registry.PIPELINE_NATIVE_EPUB,
        "native_sig": doc.sig,
        "completed_stages": ["encoding", "structure"],
        "enabled_stages": ["encoding", "structure", "proofread", "save"],
        "completed_batches": 1,
        "total_batches": 3,
        "encoding_in": "EPUB",
    }
    bc.save_proofread_checkpoint(epub, legacy_payload, ckpt_dir, preset_sig=preset_sig)
    bc.save_checkpoint_snapshot(epub, doc.projection_xml(), ckpt_dir, preset_sig=preset_sig)
    legacy_path = bc.get_proofread_checkpoint_path(epub, ckpt_dir, preset_sig=preset_sig)
    assert legacy_path.is_file()

    seen_batches = []
    monkeypatch.setattr(
        eng_mod.FB2RepairEngineV2,
        "make_client",
        lambda self, *a, **kw: _fake_client(seen_batches),
    )

    res = eng_mod.FB2RepairEngineV2().process_file(
        epub,
        fix_encoding=True,
        fix_structure=True,
        fix_typography=False,
        ai_metadata=False,
        ai_headings=False,
        ai_ocr=False,
        use_ai=True,
        ai_proofread=True,
        api_key="test-key",
        model="gpt-4o-mini",
        proofread_mode=mode_norm,
        batch_size=2,
        checkpoint_dir=ckpt_dir,
        output_format="epub",
        pipeline_mode=fmt_registry.PIPELINE_NATIVE_EPUB,
        library_dir=tmp_path / "lib",
    )
    assert res["status"] == "done"
    assert len(seen_batches) == 2
    assert not legacy_path.is_file()


def test_two_interrupted_modes_are_independent_on_restart_and_fb2_save(tmp_path, monkeypatch):
    epub = _big_epub(tmp_path, name="dual.epub", paras=6)
    ckpt_dir = tmp_path / "ckpts"
    ckpt_dir.mkdir()

    calls = []
    monkeypatch.setattr(
        eng_mod.FB2RepairEngineV2,
        "make_client",
        lambda self, *a, **kw: _fake_client(
            calls,
            stop_on_call=1 if not getattr(self, "_allow_finish", False) else None,
            eng_ref=[self],
        ),
    )

    base_kw = dict(
        fix_encoding=True,
        fix_structure=True,
        fix_typography=False,
        ai_metadata=False,
        ai_headings=False,
        ai_ocr=False,
        use_ai=True,
        ai_proofread=True,
        api_key="test-key",
        model="gpt-4o-mini",
        proofread_mode="full",
        batch_size=2,
        checkpoint_dir=ckpt_dir,
        library_dir=tmp_path / "lib",
    )
    r_nat = eng_mod.FB2RepairEngineV2().process_file(
        epub, output_format="epub", pipeline_mode=fmt_registry.PIPELINE_NATIVE_EPUB, **base_kw
    )
    calls.clear()
    r_fb2 = eng_mod.FB2RepairEngineV2().process_file(
        epub, output_format="fb2", pipeline_mode=fmt_registry.PIPELINE_FB2, **base_kw
    )
    assert r_nat["status"] == "stopped" and r_fb2["status"] == "stopped"
    assert bc.has_proofread_checkpoint(epub, checkpoint_dir=ckpt_dir, pipeline_mode="native_epub")
    assert bc.has_proofread_checkpoint(epub, checkpoint_dir=ckpt_dir, pipeline_mode="fb2")

    # Явный restart в режиме fb2 не удаляет нативный чекпоинт
    calls.clear()
    eng_restart = eng_mod.FB2RepairEngineV2()
    eng_restart._allow_finish = True
    r_fb2_done = eng_restart.process_file(
        epub, output_format="fb2", pipeline_mode=fmt_registry.PIPELINE_FB2, checkpoint_action="restart", **base_kw
    )
    assert r_fb2_done["status"] == "done"
    assert bc.has_proofread_checkpoint(epub, checkpoint_dir=ckpt_dir, pipeline_mode="native_epub")
    assert not bc.has_proofread_checkpoint(epub, checkpoint_dir=ckpt_dir, pipeline_mode="fb2")


def test_incompatible_settings_source_and_extractor_version_invalidate_resume(tmp_path, monkeypatch):
    epub = _big_epub(tmp_path, name="inval.epub", paras=6)
    ckpt_dir = tmp_path / "ckpts"
    ckpt_dir.mkdir()

    calls = []
    monkeypatch.setattr(
        eng_mod.FB2RepairEngineV2,
        "make_client",
        lambda self, *a, **kw: _fake_client(
            calls,
            stop_on_call=1 if not getattr(self, "_allow_finish", False) else None,
            eng_ref=[self],
        ),
    )

    kw = dict(
        fix_encoding=True,
        fix_structure=True,
        fix_typography=False,
        ai_metadata=False,
        ai_headings=False,
        ai_ocr=False,
        use_ai=True,
        ai_proofread=True,
        api_key="test-key",
        model="gpt-4o-mini",
        proofread_mode="full",
        batch_size=2,
        checkpoint_dir=ckpt_dir,
        output_format="epub",
        pipeline_mode=fmt_registry.PIPELINE_NATIVE_EPUB,
        library_dir=tmp_path / "lib",
    )
    assert eng_mod.FB2RepairEngineV2().process_file(epub, **kw)["status"] == "stopped"

    # Смена режима -> нет resume
    assert bc.load_resume_checkpoint(
        epub, ckpt_dir, mode="smart", pipeline_mode="native_epub"
    ) is None

    # Смена EXTRACTOR_VERSION -> invalidates native resume
    monkeypatch.setattr(native_proj_mod, "EXTRACTOR_VERSION", native_proj_mod.EXTRACTOR_VERSION + 1)
    eng2 = eng_mod.FB2RepairEngineV2()
    eng2._allow_finish = True
    res_ver = eng2.process_file(epub, **kw)
    assert res_ver["status"] == "done"
    assert res_ver.get("resumed") is not True


def test_library_save_of_stopped_native_epub_keeps_checkpoint_discoverable_by_native_sha(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FB2_STUDIO_NO_WEB", "1")
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    epub = _big_epub(tmp_path, name="stopped_ov.epub", paras=20)

    calls = []
    monkeypatch.setattr(
        eng_mod.FB2RepairEngineV2,
        "make_client",
        lambda self, *a, **kw: _fake_client(calls, stop_on_call=1, eng_ref=[self]),
    )

    svc = StudioService()
    svc.save_settings({
        "library_dir": str(lib_dir),
        "metadata_review_on_save": "off",
        "output_format": "epub",
        "model": "gpt-4o-mini",
        "api_key": "test-key",
        "base_url": "https://api.openai.com/v1",
        "proofread_mode": "full",
        "batch_size": 2,
    })
    iid = svc.add_paths([str(epub)])["added_ids"][0]
    svc.start_processing({
        "item_id": iid,
        "fix_encoding": True,
        "fix_structure": True,
        "fix_typography": False,
        "use_ai": True,
        "ai_proofread": True,
        "proofread_mode": "full",
        "batch_size": 2,
        "api_key": "test-key",
        "model": "gpt-4o-mini",
    })
    deadline = time.monotonic() + 15.0
    while svc._running and time.monotonic() < deadline:
        time.sleep(0.05)

    item = svc._items_by_id[iid]
    assert item["status"] == "stopped"
    item["editor_xml"] = item["editor_xml"].replace("Предложение номер 0", "Правлено вручную 0")
    before = epub.read_bytes()
    sv = svc.save_item_edits(iid, None)
    assert sv["ok"] is True
    assert lib_dir in Path(sv["path"]).parents and epub.read_bytes() == before
    # Книга записана в библиотеку, исходник не тронут, чекпоинт находится по native_sha256
    info = StudioService._checkpoint_info_cached(item)
    assert info is not None
    opened = StudioService()
    opened.save_settings({"library_dir": str(lib_dir), "output_format": "epub"})
    lib_id = item["library_id"]
    reopened = opened.open_from_library(lib_id)
    assert reopened["ok"] is True
    assert opened._items_by_id[reopened["active_id"]]["status"] == "stopped"
