# -*- coding: utf-8 -*-
"""Тесты релизного бэкенда: XSD, чекпоинты, форматы, защищённые блоки, ретраи, OTA."""

from __future__ import annotations

import base64
import email.utils
import json
import os
import struct
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from lxml import etree

STUDIO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = STUDIO_DIR.parent
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import backend_core as bc  # noqa: E402
import build_v2_exe as builder  # noqa: E402
import fb2_repair_app as core  # noqa: E402
import fb2_schema as fbs  # noqa: E402
import updater  # noqa: E402
import web_ui as wu  # noqa: E402

PNG_BYTES = b"\x89PNG\r\n\x1a\nrelease-binary-fixture"
PNG_B64 = base64.b64encode(PNG_BYTES).decode("ascii")


def _minimal_pe_bytes(tag: bytes = b"pe64-stub", machine: int = 0x8664) -> bytes:
    """Минимальный валидный PE-стаб (по умолчанию PE32+ AMD64) для проверок validate_windows_pe64."""
    e_lfanew = 0x80
    stub = bytearray(e_lfanew + 6)
    stub[0:2] = b"MZ"
    struct.pack_into("<I", stub, 0x3C, e_lfanew)
    stub[e_lfanew:e_lfanew + 4] = b"PE\0\0"
    struct.pack_into("<H", stub, e_lfanew + 4, machine)
    return bytes(stub) + tag


def _valid_fb2(extra_body: str = "", *, with_binary: bool = False) -> str:
    binary = ""
    if with_binary:
        binary = (
            '<binary id="cover" content-type="image/png">'
            f"{PNG_B64[:12]}\n{PNG_B64[12:]}"
            "</binary>"
        )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
  <description>
    <title-info>
      <genre>prose_classic</genre>
      <author><first-name>Иван</first-name><last-name>Иванов</last-name></author>
      <book-title>Релизная книга</book-title>
      <lang>ru</lang>
    </title-info>
    <document-info>
      <author><first-name>Иван</first-name><last-name>Иванов</last-name></author>
      <date>2024-01-01</date>
      <id>release-fixture-1</id>
      <version>1.0</version>
    </document-info>
  </description>
  <body>
    <section>
      <title><p>Глава 1</p></title>
      <p>Обычный абзац релизной книги с достаточным текстом.</p>
      {extra_body}
    </section>
  </body>
  {binary}
</FictionBook>
"""


def _broken_fb2() -> str:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
  <description><title-info><lang>ru</lang><book-title data-fix="x">Сломанная книга</book-title><author><last-name>Петров</last-name></author></title-info></description>
  <body>
    <section id="empty"></section>
    <section><title><p>Глава</p></title>
      <p>Текст со <a l:href="#missing">битой ссылкой</a> и <a l:href="#note1">живой сноской</a>.</p>
      <image l:href="#cover"/>
      <table><p>Ячейка после исправления</p></table>
    </section>
  </body>
  <body name="notes"><section id="note1"><p>Текст примечания</p></section></body>
  <binary id="cover" content-type="image/png">{PNG_B64[:10]}  {PNG_B64[10:]}</binary>
</FictionBook>
"""


class SchemaTests(unittest.TestCase):
    def test_schema_files_are_bundled_locally(self):
        schema_dir = fbs.get_schema_dir()
        for name in fbs.SCHEMA_FILES:
            self.assertTrue((schema_dir / name).is_file(), name)

    def test_valid_fb2_passes_without_fix(self):
        ok, _xml, errors, fixed, _actions = fbs.validate_or_fix_xml(
            _valid_fb2(with_binary=True), fallback_title="Книга"
        )
        self.assertTrue(ok, errors)
        self.assertFalse(fixed)

    def test_autofix_repairs_structure_and_preserves_binary_and_note_link(self):
        ok, xml, errors, fixed, _actions = fbs.validate_or_fix_xml(
            _broken_fb2(), fallback_title="Сломанная книга"
        )
        self.assertTrue(ok, errors)
        self.assertTrue(fixed)
        self.assertNotIn("data-fix", xml)
        self.assertIn("<genre>prose_classic</genre>", xml)
        self.assertIn("<document-info>", xml)
        self.assertIn('id="note1"', xml)
        self.assertIn("#note1", xml)
        self.assertNotIn("#missing", xml)
        self.assertNotIn('id="empty"', xml)
        self.assertIn("Ячейка после исправления", xml)
        root = fbs.parse_xml_text(xml)
        binary = next(el for el in root.iter() if fbs._local_name(el.tag) == "binary")
        self.assertEqual(base64.b64decode("".join((binary.text or "").split())), PNG_BYTES)

    def test_invalid_document_is_isolated_and_original_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "book.fb2"
            target.write_text("ORIGINAL", encoding="utf-8")
            result = fbs.write_fb2_file("<FictionBook><body>", target, fallback_title="Book")
            self.assertFalse(result.ok)
            self.assertFalse(result.valid)
            self.assertEqual(target.read_text(encoding="utf-8"), "ORIGINAL")
            self.assertIsNotNone(result.path)
            self.assertTrue(result.path.is_file())
            self.assertTrue(result.path.name.startswith("book_invalid"))
            self.assertIsNotNone(result.report_path)
            self.assertTrue(result.report_path.is_file())
            self.assertIn("XSD", result.report_path.read_text(encoding="utf-8"))

    def test_subtitle_stays_direct_child_of_section(self):
        ns = "http://www.gribuser.ru/xml/fictionbook/2.0"
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            f'<FictionBook xmlns="{ns}">\n'
            '  <body>\n'
            '    <section>\n'
            '      <p>До разделителя.</p>\n'
            '      <subtitle>* * *</subtitle>\n'
            '      <p>После разделителя.</p>\n'
            '    </section>\n'
            '  </body>\n'
            '</FictionBook>'
        )
        root = etree.fromstring(fb2.encode("utf-8"))
        stats = {"paragraphs_fixed": 0, "empty_removed": 0, "broken_links_removed": 0}
        bc.FB2RepairEngineV2().deterministic_pass(root, stats)
        bc.normalize_fb2_sections(root)

        wrapped = root.findall(f".//{{{ns}}}p/{{{ns}}}subtitle")
        self.assertEqual(wrapped, [], "subtitle не должен оказаться внутри <p>")

        direct = root.findall(f".//{{{ns}}}section/{{{ns}}}subtitle")
        self.assertEqual(len(direct), 1, "subtitle должен остаться прямым потомком section")

        serialized = etree.tostring(root, encoding="unicode")
        for needle in ("До разделителя", "* * *", "После разделителя"):
            self.assertIn(needle, serialized)

        ok, _xml, errors, _fixed, _actions = fbs.validate_or_fix_xml(
            serialized, fallback_title="Разделитель"
        )
        self.assertTrue(ok, errors)

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "subtitle.fb2"
            result = fbs.write_fb2_file(serialized, target, fallback_title="Разделитель")
            self.assertTrue(result.ok, result.errors)
            self.assertTrue(result.valid, result.errors)
            invalid_files = [p.name for p in Path(tmp).iterdir() if "_invalid" in p.name]
            self.assertEqual(invalid_files, [])


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.src = self.tmp / "book.fb2"
        self.src.write_text(_valid_fb2(), encoding="utf-8")
        self.ckpt_dir = self.tmp / "checkpoints"

    def tearDown(self):
        self._tmp.cleanup()

    def _payload(self, preset: str, *, updated_at: float | None = None) -> dict:
        return {
            "version": 5,
            "source_sha256": bc.make_checkpoint_sig(self.src),
            "preset_sig": preset,
            "proofread_mode": "smart",
            "total_batches": 5,
            "completed_batches": 2,
            "completed_batch_indexes": [1, 2],
            "applied": {"0": {"before": "было", "after": "стало", "span_before": "было", "span_after": "стало"}},
            "pending": [{"p_idx": 1, "span_before": "а", "span_after": "б"}],
            "book_proper_nouns": ["Велес"],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30, "requests": 2, "cost_usd": 0.01},
            "updated_at": updated_at if updated_at is not None else time.time(),
        }

    def test_save_load_info_and_preset_isolation(self):
        preset = bc.make_checkpoint_preset_sig("smart", 25)
        bc.save_proofread_checkpoint(self.src, self._payload(preset), checkpoint_dir=self.ckpt_dir, preset_sig=preset)
        info = bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir)
        self.assertIsNotNone(info)
        self.assertEqual((info["completed_batches"], info["total_batches"]), (2, 5))
        loaded = bc.load_proofread_checkpoint(
            self.src, "smart", checkpoint_dir=self.ckpt_dir, preset_sig=preset
        )
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["book_proper_nouns"], ["Велес"])
        self.assertEqual(loaded["usage"]["prompt_tokens"], 120)
        self.assertIsNone(
            bc.load_proofread_checkpoint(
                self.src, "smart", checkpoint_dir=self.ckpt_dir, preset_sig="other-preset"
            )
        )
        self.assertIsNone(bc.load_proofread_checkpoint(self.src, "full", checkpoint_dir=self.ckpt_dir))

    def _write_raw_checkpoint(self, version: int, preset: str) -> Path:
        payload = self._payload(preset)
        payload["version"] = version
        cp_path = bc.get_proofread_checkpoint_path(
            self.src, checkpoint_dir=self.ckpt_dir, preset_sig=preset
        )
        cp_path.parent.mkdir(parents=True, exist_ok=True)
        cp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return cp_path

    def test_v5_checkpoint_resumes_and_reports_version(self):
        preset = bc.make_checkpoint_preset_sig("smart", 25)
        cp_path = self._write_raw_checkpoint(5, preset)
        self.assertTrue(cp_path.is_file())

        info = bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir)
        self.assertIsNotNone(info)
        self.assertEqual(info["version"], 5)
        self.assertEqual((info["completed_batches"], info["total_batches"]), (2, 5))

        loaded = bc.load_proofread_checkpoint(
            self.src, "smart", checkpoint_dir=self.ckpt_dir, preset_sig=preset
        )
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["version"], 5)
        self.assertEqual(loaded["book_proper_nouns"], ["Велес"])

    def test_legacy_v3_v4_rejected_but_cleared_by_sha_without_crash(self):
        cp_paths: list[Path] = []
        for version in (3, 4):
            preset = f"legacy-preset-v{version}"
            cp_path = self._write_raw_checkpoint(version, preset)
            cp_paths.append(cp_path)
            snapshot = cp_path.with_name(f"{cp_path.stem}.snapshot.preprocess.xml")
            snapshot.write_text("<FictionBook/>", encoding="utf-8")

        self.assertIsNone(bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir))
        self.assertIsNone(
            bc.load_proofread_checkpoint(self.src, "smart", checkpoint_dir=self.ckpt_dir)
        )
        self.assertIsNone(
            bc.load_resume_checkpoint(self.src, checkpoint_dir=self.ckpt_dir, mode="smart")
        )

        bc.clear_proofread_checkpoint(self.src, checkpoint_dir=self.ckpt_dir)
        for cp_path in cp_paths:
            self.assertFalse(cp_path.exists())
            snapshot = cp_path.with_name(f"{cp_path.stem}.snapshot.preprocess.xml")
            self.assertFalse(snapshot.exists())
        self.assertEqual(list(self.ckpt_dir.glob("proofread_*.json")), [])
        self.assertEqual(list(self.ckpt_dir.glob("proofread_*.snapshot.*")), [])

    def test_future_version_999_is_rejected_safely(self):
        preset = "future-preset-v999"
        cp_path = self._write_raw_checkpoint(999, preset)
        payload = json.loads(cp_path.read_text(encoding="utf-8"))

        self.assertIsNone(bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir))
        self.assertIsNone(
            bc.load_resume_checkpoint(
                self.src, checkpoint_dir=self.ckpt_dir, mode="smart", preset_sig=preset
            )
        )
        self.assertFalse(bc.validate_checkpoint_resume(self.src, payload))

        bc.clear_proofread_checkpoint(self.src, checkpoint_dir=self.ckpt_dir)
        self.assertFalse(cp_path.exists())

    def test_clear_and_ttl_cleanup(self):
        preset = bc.make_checkpoint_preset_sig("smart", 25)
        bc.save_proofread_checkpoint(self.src, self._payload(preset), checkpoint_dir=self.ckpt_dir, preset_sig=preset)
        bc.clear_proofread_checkpoint(self.src, checkpoint_dir=self.ckpt_dir, preset_sig=preset)
        self.assertIsNone(bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir))

        old = time.time() - 8 * 24 * 3600
        bc.save_proofread_checkpoint(
            self.src, self._payload(preset, updated_at=old), checkpoint_dir=self.ckpt_dir, preset_sig=preset
        )
        self.assertGreaterEqual(bc.cleanup_stale_checkpoints(self.ckpt_dir, max_age_days=7), 1)
        self.assertIsNone(bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir))

    def test_bridge_queue_counts_and_discard(self):
        old_appdata = os.environ.get("APPDATA")
        os.environ["APPDATA"] = str(self.tmp / "appdata")
        try:
            preset = bc.make_checkpoint_preset_sig("smart", 25)
            bc.save_proofread_checkpoint(self.src, self._payload(preset), preset_sig=preset)
            bridge = wu.WebBridge(config_path=self.tmp / "cfg.json", library_data_dir=self.tmp / "lib")
            added = bridge.add_paths([str(self.src)])
            self.assertTrue(added["queue"][0]["has_checkpoint"])
            self.assertEqual(added["queue"][0]["checkpoint_completed"], 2)
            self.assertEqual(added["queue"][0]["checkpoint_total"], 5)
            self.assertIn("2 из 5 порций", added["queue"][0]["checkpoint_text"])
            cleared = bridge.discard_item_checkpoint(added["active_id"])
            self.assertTrue(cleared["ok"])
            self.assertFalse(cleared["queue"][0]["has_checkpoint"])
        finally:
            if old_appdata is None:
                os.environ.pop("APPDATA", None)
            else:
                os.environ["APPDATA"] = old_appdata


class OverallProgressTests(unittest.TestCase):
    PRELIM = ["encoding", "structure", "ocr", "headings", "metadata"]
    ALL_WITH_PROOFREAD = ["encoding", "structure", "ocr", "headings", "metadata", "proofread", "save"]
    ALL_WITHOUT_PROOFREAD = ["encoding", "structure", "ocr", "headings", "metadata", "save"]

    def test_prelim_stages_before_proofread_give_about_18_percent(self):
        pct = bc.compute_overall_progress(
            self.PRELIM,
            enabled_stages=self.ALL_WITH_PROOFREAD,
            current_stage="proofread",
            proofread_done=0,
            proofread_total=5,
        )
        self.assertIsInstance(pct, float)
        self.assertGreaterEqual(pct, 18.0)
        self.assertLess(pct, 19.0)
        self.assertNotEqual(round(pct), 1)

    def test_proofread_fraction_increases_progress(self):
        p_zero = bc.compute_overall_progress(
            self.PRELIM,
            enabled_stages=self.ALL_WITH_PROOFREAD,
            current_stage="proofread",
            proofread_done=0,
            proofread_total=5,
        )
        p_half = bc.compute_overall_progress(
            self.PRELIM,
            enabled_stages=self.ALL_WITH_PROOFREAD,
            current_stage="proofread",
            proofread_done=2,
            proofread_total=5,
        )
        p_full = bc.compute_overall_progress(
            self.PRELIM,
            enabled_stages=self.ALL_WITH_PROOFREAD,
            current_stage="proofread",
            proofread_done=5,
            proofread_total=5,
        )
        self.assertAlmostEqual(p_half, 50.0, places=3)
        self.assertGreater(p_half, p_zero)
        self.assertGreater(p_full, p_half)
        self.assertLessEqual(p_full, 99.0)

    def test_completed_save_is_100_and_unfinished_is_capped_at_99(self):
        unfinished = bc.compute_overall_progress(
            ["encoding", "structure", "ocr", "headings", "metadata", "proofread"],
            enabled_stages=self.ALL_WITH_PROOFREAD,
            current_stage="save",
            stage_fraction=1.0,
        )
        self.assertEqual(unfinished, 99.0)
        finished = bc.compute_overall_progress(
            self.ALL_WITH_PROOFREAD,
            enabled_stages=self.ALL_WITH_PROOFREAD,
        )
        self.assertEqual(finished, 100.0)

    def test_without_proofread_weights_and_disabled_stages(self):
        p_save_half = bc.compute_overall_progress(
            self.PRELIM,
            enabled_stages=self.ALL_WITHOUT_PROOFREAD,
            current_stage="save",
            stage_fraction=0.5,
        )
        self.assertAlmostEqual(p_save_half, 95.0, places=3)
        done = bc.compute_overall_progress(
            self.ALL_WITHOUT_PROOFREAD,
            enabled_stages=self.ALL_WITHOUT_PROOFREAD,
        )
        self.assertEqual(done, 100.0)
        # Отключённый OCR считается закрытым и не занижает прогресс.
        disabled = bc.compute_overall_progress(
            ["encoding", "structure", "headings", "metadata"],
            enabled_stages=["encoding", "structure", "headings", "metadata", "proofread", "save"],
            current_stage="proofread",
            proofread_done=0,
            proofread_total=5,
        )
        self.assertGreaterEqual(disabled, 18.0)
        self.assertLess(disabled, 19.0)
        # Для не-proofread этапа используется stage_fraction.
        stage_partial = bc.compute_overall_progress(
            ["encoding"],
            enabled_stages=self.ALL_WITH_PROOFREAD,
            current_stage="structure",
            stage_fraction=0.5,
        )
        self.assertAlmostEqual(stage_partial, 4.0, places=3)


class CheckpointProgressInfoTests(unittest.TestCase):
    PRELIM = ["encoding", "structure", "ocr", "headings", "metadata"]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.src = self.tmp / "book.fb2"
        self.src.write_text(_valid_fb2(), encoding="utf-8")
        self.ckpt_dir = self.tmp / "checkpoints"

    def tearDown(self):
        self._tmp.cleanup()

    def _write_raw(self, extra: dict, preset: str = "progress-preset") -> Path:
        payload = {
            "version": 5,
            "source_sha256": bc.make_checkpoint_sig(self.src),
            "preset_sig": preset,
            "proofread_mode": "smart",
            "updated_at": time.time(),
        }
        payload.update(extra)
        cp_path = bc.get_proofread_checkpoint_path(
            self.src, checkpoint_dir=self.ckpt_dir, preset_sig=preset
        )
        cp_path.parent.mkdir(parents=True, exist_ok=True)
        cp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return cp_path

    def test_old_v5_without_overall_pct_computes_progress_not_one(self):
        self._write_raw(
            {
                "completed_stages": self.PRELIM,
                "completed_batches": 0,
                "total_batches": 5,
            }
        )
        info = bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir)
        self.assertIsNotNone(info)
        self.assertEqual(info["pct_source"], "computed")
        self.assertGreaterEqual(info["pct"], 18)
        self.assertLessEqual(info["pct"], 19)
        self.assertNotEqual(info["pct"], 1)
        loaded = bc.load_proofread_checkpoint(
            self.src, "smart", checkpoint_dir=self.ckpt_dir, preset_sig="progress-preset"
        )
        self.assertIsNotNone(loaded)

    def test_new_checkpoint_uses_stored_overall_pct_and_pct_alias(self):
        self._write_raw(
            {
                "completed_stages": self.PRELIM,
                "completed_batches": 2,
                "total_batches": 5,
                "overall_pct": 55.0,
            }
        )
        info = bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir)
        self.assertIsNotNone(info)
        self.assertEqual(info["pct_source"], "stored")
        self.assertEqual(info["pct"], 55)
        self.assertEqual(info["overall_pct"], 55.0)

        # Старый алиас pct также принимается как сохранённый прогресс.
        self._write_raw(
            {
                "completed_stages": self.PRELIM,
                "completed_batches": 1,
                "total_batches": 5,
                "pct": 37,
            }
        )
        info_alias = bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir)
        self.assertIsNotNone(info_alias)
        self.assertEqual(info_alias["pct"], 37)

    def test_invalid_stored_pct_falls_back_to_computed(self):
        self._write_raw(
            {
                "completed_stages": self.PRELIM,
                "completed_batches": 0,
                "total_batches": 5,
                "overall_pct": 150,
                "pct": "broken",
            }
        )
        info = bc.get_proofread_checkpoint_info(self.src, checkpoint_dir=self.ckpt_dir)
        self.assertIsNotNone(info)
        self.assertEqual(info["pct_source"], "computed")
        self.assertGreaterEqual(info["pct"], 18)
        self.assertLessEqual(info["pct"], 19)

    def test_optional_fields_roundtrip_and_backward_compatible_update(self):
        preset = bc.make_checkpoint_preset_sig("smart", 25)
        enabled = ["encoding", "structure", "ocr", "headings", "metadata", "proofread", "save"]
        payload = {
            "version": 5,
            "source_sha256": bc.make_checkpoint_sig(self.src),
            "preset_sig": preset,
            "proofread_mode": "smart",
            "total_batches": 5,
            "completed_batches": 2,
            "completed_stages": self.PRELIM,
            "updated_at": time.time(),
            "overall_pct": 42.5,
            "enabled_stages": enabled,
            "current_stage": "proofread",
            "stage_fraction": 0.25,
        }
        bc.save_proofread_checkpoint(self.src, payload, checkpoint_dir=self.ckpt_dir, preset_sig=preset)
        loaded = bc.load_proofread_checkpoint(
            self.src, "smart", checkpoint_dir=self.ckpt_dir, preset_sig=preset
        )
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["overall_pct"], 42.5)
        self.assertEqual(loaded["pct"], 42.5)
        self.assertEqual(loaded["enabled_stages"], enabled)
        self.assertEqual(loaded["current_stage"], "proofread")
        self.assertEqual(loaded["stage_fraction"], 0.25)

        updated = bc.update_checkpoint_progress(
            self.src,
            self.ckpt_dir,
            preset_sig=preset,
            completed_stage="metadata",
            completed_batches=3,
            total_batches=5,
            overall_pct=63,
            enabled_stages=enabled,
            current_stage="proofread",
            stage_fraction=0.5,
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated["overall_pct"], 63.0)
        self.assertEqual(updated["pct"], 63.0)
        self.assertEqual(updated["enabled_stages"], enabled)
        self.assertEqual(updated["current_stage"], "proofread")
        self.assertEqual(updated["stage_fraction"], 0.5)


class EncodingAndZipTests(unittest.TestCase):
    def _check_encoding(self, label: str, codec: str, phrase: str) -> None:
        xml = (
            f'<?xml version="1.0" encoding="{label}"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"><description/>'
            f'<body><section><p>{phrase}</p></section></body></FictionBook>'
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.fb2"
            path.write_bytes(xml.encode(codec))
            loaded, _enc = bc.load_file_as_fb2_xml_v2(path)
            self.assertIn(phrase, loaded)

    def test_supported_encodings(self):
        self._check_encoding("windows-1251", "cp1251", "Привет из русской книги")
        self._check_encoding("koi8-r", "koi8-r", "Привет из русской книги")
        self._check_encoding("windows-1252", "cp1252", "“Hello” — cp1252")
        self._check_encoding("utf-8", "utf-8", "Привет из русской книги")

    def test_fb2_zip_windows1251_cover_and_root_choice(self):
        self.assertEqual(core.FB2RepairEngine.detect_encoding("Привет".encode("cp1251")), "windows-1251")
        xml = _valid_fb2(with_binary=True).replace(
            '<?xml version="1.0" encoding="utf-8"?>', '<?xml version="1.0" encoding="windows-1251"?>'
        )
        decoy = _valid_fb2().replace("Релизная книга", "Не та книга")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.fb2.zip"
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("nested/decoy.fb2", decoy)
                zf.writestr("book.fb2", xml.encode("cp1251"))
            loaded, _enc = bc.load_file_as_fb2_xml_v2(path)
            self.assertIn("Релизная книга", loaded)
            self.assertNotIn("Не та книга", loaded)
            self.assertIn(PNG_B64[:24], "".join(loaded.split()))


class ProtectedStructureTests(unittest.TestCase):
    def _root(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
  <description><title-info><book-title>Защита</book-title></title-info></description>
  <body>
    <section>
      <title><p>Глава</p></title>
      <p>Обычная строка ,с запятой</p>
      <epigraph><p>Эпиграф ,с запятой</p></epigraph>
      <poem><stanza><v>Первая строка стихотворения ,запятая</v><v>вторая строка продолжается</v></stanza></poem>
      <table><tr><td><p>Ячейка ,с запятой</p></td></tr></table>
      <p>Текст <a l:href="#note1">сноска</a> и <a l:href="#missing">битая</a>.</p>
    </section>
  </body>
  <body name="notes"><section id="note1"><p>Примечание к сноске</p></section></body>
</FictionBook>"""
        return etree.fromstring(xml.encode("utf-8"))

    def test_protected_paragraphs_are_not_editable_candidates(self):
        root = self._root()
        texts = ["".join(p.itertext()) for p in bc.iter_editable_paragraphs(root)]
        self.assertTrue(any("Обычная строка" in t for t in texts))
        self.assertFalse(any("Ячейка" in t for t in texts))
        self.assertFalse(any("Первая строка стихотворения" in t for t in texts))

    def test_ocr_pairs_skip_poem_table_epigraph_and_notes(self):
        root = self._root()
        engine = bc.FB2RepairEngineV2()
        joined = " ".join("".join(a.itertext()) + " " + "".join(b.itertext()) for a, b in engine.collect_ocr_pairs(root))
        self.assertNotIn("Первая строка стихотворения", joined)
        self.assertNotIn("вторая строка продолжается", joined)
        self.assertNotIn("Ячейка", joined)
        self.assertNotIn("Эпиграф", joined)

    def test_typography_and_broken_links_preserve_valid_note(self):
        root = self._root()
        engine = bc.FB2RepairEngineV2()
        engine.fix_typography_pass(root, {})
        all_text = "".join(root.itertext())
        self.assertIn("Эпиграф ,с запятой", all_text)
        self.assertIn("Ячейка ,с запятой", all_text)
        self.assertIn("Первая строка стихотворения ,запятая", all_text)
        removed = engine.fix_broken_links(root)
        self.assertEqual(removed, 1)
        hrefs = [a.get(bc.L_HREF) for a in root.iter(f"{bc.F}a")]
        self.assertEqual(hrefs, ["#note1"])
        self.assertIn("битая", "".join(root.itertext()))


class _FakeHttpResponse:
    def __init__(self, status: int, headers: dict | None = None):
        self.status_code = status
        self.headers = headers or {}


class _TransientApiError(Exception):
    def __init__(self, status: int, headers: dict | None = None):
        super().__init__(f"HTTP {status}")
        self.status_code = status
        self.response = _FakeHttpResponse(status, headers)


class _FakeCompletions:
    def __init__(self, failures: int, status: int = 429):
        self.calls = 0
        self.failures = failures
        self.status = status

    def create(self, **_kwargs):
        self.calls += 1
        if self.calls <= self.failures:
            raise _TransientApiError(self.status)
        message = SimpleNamespace(content='{"ok": true}', finish_reason="stop")
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None)


class RetryTests(unittest.TestCase):
    def setUp(self):
        self._old_delays = bc._NETWORK_RETRY_DELAYS
        bc._NETWORK_RETRY_DELAYS = (0.01, 0.02, 0.03)
        self._old_rate_delays = bc._RATE_LIMIT_RETRY_DELAYS
        bc._RATE_LIMIT_RETRY_DELAYS = (0.01, 0.02, 0.03, 0.04, 0.05)
        self.addCleanup(lambda: setattr(bc, "_NETWORK_RETRY_DELAYS", self._old_delays))
        self.addCleanup(lambda: setattr(bc, "_RATE_LIMIT_RETRY_DELAYS", self._old_rate_delays))

    def test_retry_after_seconds_and_http_date(self):
        self.assertEqual(bc.retry_after_seconds(_TransientApiError(429, {"Retry-After": "7"})), 7.0)
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        future = email.utils.format_datetime(now + timedelta(seconds=9))
        self.assertEqual(
            bc.retry_after_seconds(_TransientApiError(503, {"retry-after": future}), now=now),
            9.0,
        )
        self.assertEqual(bc.network_retry_delay(_TransientApiError(503, {"Retry-After": "4"}), 0), 4.0)
        self.assertTrue(bc.is_transient_network_error(_TransientApiError(503)))
        self.assertTrue(bc.is_transient_network_error(TimeoutError("x")))
        self.assertFalse(bc.is_transient_network_error(_TransientApiError(400)))

    def test_429_is_retried_until_success(self):
        completions = _FakeCompletions(failures=2, status=429)
        client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        engine = bc.FB2RepairEngineV2()
        result = engine._ask_llm(client, "test-model", "system", "user", stage_label="test", no_think=True)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(completions.calls, 3)

    def test_wait_is_interruptible_by_stop_event(self):
        import threading

        stop = threading.Event()
        stop.set()
        engine = bc.FB2RepairEngineV2(stop_event=stop)
        with self.assertRaises(core.StopRequested):
            engine._wait_network_retry(30.0)


class ReleaseBuildTests(unittest.TestCase):
    def test_build_command_onedir_includes_schemas(self):
        cmd = builder._build_command("FB2RepairStudio_v2.3.0", "--onedir")
        joined = "\n".join(cmd)
        self.assertIn("--onedir", cmd)
        self.assertIn("schemas", joined)
        self.assertIn("fb2_schema", cmd)

    def test_workflow_contract(self):
        workflow = (ROOT_DIR / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        for needle in (
            'tags:\n      - "v*"',
            "workflow_dispatch",
            "windows-latest",
            'python-version: "3.14.x"',
            "--onedir",
            "FB2-Repair-Studio-Setup-v$version-win64.exe",
            "FB2-Repair-Studio-v$version-win64.zip",
            "ISCC.exe",
            "/DAppVersion=$version",
            "sha256sums.txt",
            "softprops/action-gh-release@v2",
            "python -m pytest -q --tb=short -n auto studio_v2/tests",
            "needs: [test, build]",
            "Python.Runtime.dll",
            ".exe.config",
            "--smoke-test",
            "Zone.Identifier",
            "loadFromRemoteSources",
        ):
            self.assertIn(needle, workflow)

    def test_inno_setup_script_contract(self):
        script = (ROOT_DIR / "installer" / "setup.iss").read_text(encoding="utf-8")
        for needle in (
            "AppId={{322E8A4C-48BC-4959-A112-C6F508C8BFB0}",
            "#ifndef AppVersion",
            "PrivilegesRequired=lowest",
            "DefaultDirName={localappdata}\\Programs\\FB2 Repair Studio",
            "ArchitecturesAllowed=x64compatible",
            "ArchitecturesInstallIn64BitMode=x64compatible",
            "Compression=lzma2/max",
            "SolidCompression=yes",
            'MessagesFile: "compiler:Languages\\Russian.isl"',
            'MessagesFile: "compiler:Default.isl"',
            "Type: filesandordirs; Name: \"{app}\\_internal\"",
            "ignoreversion recursesubdirs createallsubdirs",
            "CloseApplications=yes",
            "CloseApplicationsFilter=*.exe,*.dll",
            "nowait postinstall skipifsilent",
            "Check: ShouldAutoStart",
            "{param:WAITPID|}",
            "WaitForSingleObject(ProcessHandle, 10000)",
            "{param:AUTOSTART|0}",
            "procedure DeleteOldVersionedExes",
            "FB2RepairStudio_v*.exe",
            "CompareText(FindRec.Name, '{#AppExeName}')",
            "DeleteFile(Candidate + '.config')",
            "if CurStep = ssPostInstall then",
            "#ifndef AppSourceDir",
        ):
            self.assertIn(needle, script)
        self.assertIn("Source: \"{#AppSourceDir}\\*\"", script)

    def test_build_command_collects_dotnet_runtime(self):
        cmd = builder._build_command("FB2RepairStudio_v2.3.2", "--onedir")
        for pkg in ("webview", "pythonnet", "clr_loader"):
            idx = cmd.index(pkg)
            self.assertEqual(cmd[idx - 1], "--collect-all")

    def test_exe_config_written_next_to_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "FB2-Repair-Studio.exe"
            exe.write_bytes(b"MZ")
            config = builder.write_exe_config(exe)
            self.assertEqual(config.name, "FB2-Repair-Studio.exe.config")
            self.assertEqual(config.parent, exe.parent)
            text = config.read_text(encoding="utf-8")
            self.assertIn('<loadFromRemoteSources enabled="true"/>', text)
            root = etree.fromstring(text.encode("utf-8"))
            self.assertEqual(root.tag, "configuration")

    def test_zone_identifier_strip_runs_before_webview_import(self):
        text = (STUDIO_DIR / "app" / "desktop" / "launcher.py").read_text(encoding="utf-8")
        strip_idx = text.index("def _strip_windows_zone_identifier")
        call_idx = text.index("_strip_windows_zone_identifier()", strip_idx + 10)
        import_idx = text.index("import webview")
        self.assertLess(strip_idx, import_idx)
        self.assertLess(call_idx, import_idx)
        self.assertIn("Zone.Identifier", text[strip_idx:call_idx])
        self.assertIn("--smoke-test", text)
        self.assertIn("webview.platforms.winforms", text)

    def test_strip_removes_only_dotnet_dll_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            expected = []
            for rel in (
                "pythonnet/runtime/Python.Runtime.dll",
                "clr_loader/ffi/dlls/amd64/ClrLoader.dll",
                "webview/platforms/WinForms.dll",
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"MZ")
                expected.append(p)
            other = root / "lxml" / "etree.dll"
            other.parent.mkdir(parents=True, exist_ok=True)
            other.write_bytes(b"MZ")

            removed: list[str] = []

            def fake_remove(path):
                removed.append(str(path))
                raise FileNotFoundError(path)

            with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", str(root), create=True), \
                mock.patch.object(wu.os, "remove", side_effect=fake_remove):
                wu._strip_windows_zone_identifier()

            self.assertEqual(len(removed), len(expected))
            for p in expected:
                self.assertIn(f"{p}:Zone.Identifier", removed)
            self.assertTrue(all("lxml" not in r for r in removed))

    def test_smoke_test_loads_clr_winforms_backend(self):
        if sys.platform != "win32":
            self.skipTest("Windows .NET backend")
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "smoke.json"
            code = wu._run_smoke_test(str(report))
            self.assertEqual(code, 0)
            data = json.loads(report.read_text(encoding="utf-8"))
            self.assertTrue(data["ok"], data)
            self.assertIn("python_runtime_dll_found", data["checks"])
            self.assertIn("clr_import_ok", data["checks"])
            self.assertIn("winforms_backend_ok", data["checks"])

    def test_frontend_checkpoint_block_contract(self):
        _front = STUDIO_DIR / "frontend"
        app_js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((_front / "js").glob("*.js")))
        review_js = (_front / "js" / "review.js").read_text(encoding="utf-8")
        css = "\n".join(p.read_text(encoding="utf-8") for p in sorted((_front / "css").glob("*.css")))
        ru_js = (_front / "js" / "locales" / "ru.js").read_text(encoding="utf-8")
        self.assertNotIn("Найден сохранённый прогресс", app_js)
        self.assertIn('t("rev.ckptBatch"', review_js)
        self.assertIn("Порция {done} из {total}", ru_js)
        self.assertIn("is-secondary", review_js)
        self.assertIn("normalizeAuthorDisplay", review_js)
        self.assertIn("data-ckpt-resume", app_js)
        self.assertIn("data-ckpt-restart", app_js)
        self.assertIn("checkpoint_action", app_js)
        self.assertIn(".q-ckpt-block", css)
        self.assertIn("grid-column: 1 / -1", css)
        self.assertIn(".q-ckpt-btn.is-secondary", css)

    def test_ota_onedir_updates_whole_directory_with_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_dir = root / "current" / "FB2RepairStudio_v2.3.0"
            (current_dir / "_internal").mkdir(parents=True)
            current_exe = current_dir / "FB2RepairStudio_v2.3.0.exe"
            current_exe.write_bytes(_minimal_pe_bytes(b"old"))
            (current_dir / "_internal" / "old.txt").write_text("old", encoding="utf-8")

            zip_path = root / "update.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("FB2RepairStudio_v2.4.0.exe", _minimal_pe_bytes(b"new"))
                zf.writestr("_internal/data.txt", "new data")

            result = updater.apply_windows_update(
                zip_path, current_exe=current_exe, pid=12345, dry_run=True
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["mode"], "onedir")
            self.assertEqual(result["installer_mode"], "onedir-replace")
            self.assertEqual(result["target_dir"], str(current_dir))
            self.assertIsNotNone(result["backup_dir"])
            script = result["script_text"]
            self.assertIn("$TargetPid = 12345", script)
            self.assertIn("Move-Item -LiteralPath $TargetDir -Destination $BackupDir", script)
            self.assertIn("Move-Item -LiteralPath $NewDir -Destination $TargetDir", script)
            self.assertIn("--self-test", script)
            self.assertIn("Invoke-Rollback", script)
            self.assertIn("-WorkingDirectory $env:TEMP", script)
            self.assertNotIn("GEQ 60", script)
            self.assertIn("FB2RepairStudio_v2.4.0.exe", result["launch_exe"])

    def test_ota_onefile_zip_keeps_legacy_exe_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_exe = root / "FB2RepairStudio_v2.exe"
            current_exe.write_bytes(_minimal_pe_bytes(b"old"))
            zip_path = root / "update.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("FB2RepairStudio_v2.exe", _minimal_pe_bytes(b"new"))
            result = updater.apply_windows_update(
                zip_path, current_exe=current_exe, pid=12345, dry_run=True
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["mode"], "onefile")
            self.assertEqual(result["installer_mode"], "onefile")
            self.assertIn("Copy-Item -LiteralPath $StagedExe -Destination $TargetExe", result["script_text"])
            self.assertIn("Copy-Item -LiteralPath $BackupExe -Destination $TargetExe", result["script_text"])

    def test_ota_onefile_current_can_move_to_onedir_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_exe = root / "FB2RepairStudio_v2.3.0.exe"
            current_exe.write_bytes(_minimal_pe_bytes(b"old-onefile"))
            zip_path = root / "update.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("FB2RepairStudio_v2.3.1.exe", _minimal_pe_bytes(b"new"))
                zf.writestr("_internal/data.txt", "new data")
            result = updater.apply_windows_update(
                zip_path, current_exe=current_exe, pid=12345, dry_run=True
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["installer_mode"], "onedir-new")
            self.assertTrue(result["target_dir"].endswith("_app"))
            self.assertIn("onedir-new", result["script_text"])

    def test_ota_zip_slip_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_exe = root / "FB2RepairStudio_v2.exe"
            current_exe.write_bytes(_minimal_pe_bytes(b"old"))
            zip_path = root / "update.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("FB2RepairStudio_v2.exe", _minimal_pe_bytes(b"new"))
                zf.writestr("../evil.exe", b"evil")
            result = updater.apply_windows_update(
                zip_path, current_exe=current_exe, pid=12345, dry_run=True
            )
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["code"], "update_package_corrupt")
            self.assertEqual(result["failed_step"], "verify")
            self.assertIn("недопустимый путь", result["detail"])
            self.assertNotIn("недопустимый путь", result["message"])
            self.assertFalse((root / "evil.exe").exists())

    def test_ota_corrupt_zip_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_exe = root / "FB2RepairStudio_v2.exe"
            current_exe.write_bytes(_minimal_pe_bytes(b"old"))
            zip_path = root / "update.zip"
            zip_path.write_bytes(b"not a zip")
            result = updater.apply_windows_update(
                zip_path, current_exe=current_exe, pid=12345, dry_run=True
            )
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["code"], "update_package_corrupt")
            self.assertEqual(result["failed_step"], "verify")
            self.assertNotIn("BadZipFile", result["message"])

    def test_ota_installed_accepts_pe32_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_exe = root / "FB2RepairStudio_v2.3.0.exe"
            current_exe.write_bytes(_minimal_pe_bytes(b"old"))
            (root / "unins000.exe").write_bytes(_minimal_pe_bytes(b"unins"))
            setup = root / "FB2-Repair-Studio-Setup-v2.4.0-win64.exe"
            setup.write_bytes(_minimal_pe_bytes(b"setup", machine=0x014C))
            result = updater.apply_windows_update(
                setup, current_exe=current_exe, pid=12345, dry_run=True
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["installer_mode"], "inno-setup")
            self.assertIn("/WAITPID=12345", result["command"])


class Sub11AuthorAndEventsContractTests(unittest.TestCase):
    def test_normalize_author_display_placeholders_and_real_author(self):
        from app.core import library as lib_mod

        for raw in ("", "   ", None, "Unknown", "UNKNOWN", "неизвестен", "Неизвестно",
                    "Неизвестный автор", "n/a", "N/A", "na", "none", "None", "null", "-",
                    "Unknown Unknown", "Неизвестен Неизвестен", "unknown, unknown",
                    "  Неизвестный   Неизвестный  ", "без автора", "Без автора",
                    "Unknown.", "—", "«Unknown»"):
            self.assertEqual(lib_mod.normalize_author_display(raw), "Без автора", raw)
        for raw in ("Иван Иванов", "Лев Толстой", "Unknown Иван", "Иван Unknown"):
            expected = raw if raw == raw.strip() else raw.strip()
            self.assertEqual(lib_mod.normalize_author_display(raw), expected, raw)
        self.assertEqual(lib_mod.normalize_author_display("  Лев Толстой  "), "Лев Толстой")

    def test_library_entry_has_author_display_without_mutating_raw_author(self):
        from app.core import library as lib_mod

        with tempfile.TemporaryDirectory() as tmp:
            store = lib_mod.LibraryStore(Path(tmp) / "lib")
            store.upsert_entry({"id": "lib_unknown", "author": "Unknown", "title": "Книга 1"})
            store.upsert_entry({"id": "lib_real", "author": "Иван Иванов", "title": "Книга 2"})
            store.upsert_entry(
                {"id": "lib_double_unknown", "author": "Unknown Unknown", "title": "Книга 3"}
            )
            store.upsert_entry(
                {"id": "lib_mixed", "author": "Unknown Иван", "title": "Книга 4"}
            )
            by_id = {e["id"]: e for e in store.list_entries()}
            self.assertEqual(by_id["lib_unknown"]["author"], "Unknown")
            self.assertEqual(by_id["lib_unknown"]["author_display"], "Без автора")
            self.assertEqual(by_id["lib_double_unknown"]["author"], "Unknown Unknown")
            self.assertEqual(by_id["lib_double_unknown"]["author_display"], "Без автора")
            self.assertEqual(by_id["lib_real"]["author"], "Иван Иванов")
            self.assertEqual(by_id["lib_real"]["author_display"], "Иван Иванов")
            self.assertEqual(by_id["lib_mixed"]["author"], "Unknown Иван")
            self.assertEqual(by_id["lib_mixed"]["author_display"], "Unknown Иван")

    def test_queue_and_preview_contain_book_author_display(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "unknown_author.fb2"
            src.write_text(
                _valid_fb2().replace(
                    "<author><first-name>Иван</first-name><last-name>Иванов</last-name></author>",
                    "<author><first-name></first-name><last-name>Unknown</last-name></author>",
                    1,
                ),
                encoding="utf-8",
            )
            bridge = wu.WebBridge(
                config_path=tmp_path / "cfg.json",
                library_data_dir=tmp_path / "lib",
            )
            added = bridge.add_paths([str(src)])
            item = added["queue"][0]
            self.assertEqual(item.get("book_author"), "Unknown")
            self.assertEqual(item.get("book_author_display"), "Без автора")
            preview = added.get("preview") or {}
            self.assertEqual(preview.get("book_author_display"), "Без автора")

    def test_make_edit_card_preserves_new_engine_fields_and_extra(self):
        ev = {
            "kind": "ocr",
            "category": "переносы",
            "confidence": "confident",
            "decision": "accepted",
            "reason": "Склейка",
            "summary": "Склейка переносов",
            "group_key": "ocr_wrap",
            "group_label": "Склейка переносов",
            "before": "длин- ный",
            "after": "длинный",
            "span_before": "длин- ный",
            "span_after": "длинный",
            "before_html": "<b>длин-</b> ный",
            "after_html": "<b>длинный</b>",
            "sentence_before": "Он увидел длин- ный мост.",
            "sentence_after": "Он увидел длинный мост.",
            "sentence_before_html": "Он увидел <b>длин-</b> ный мост.",
            "sentence_after_html": "Он увидел <b>длинный</b> мост.",
            "search_text": "длинный",
            "chapter": "Глава 1",
            "p_idx": 5,
            "context_before": "До.",
            "context_after": "После.",
            "revertible": False,
            "extra": {"pair_id": "p-1", "merge_source": "hyphen", "hard_wrap": True},
        }
        card = wu.WebBridge._make_edit_card(ev, "ed_1")
        for key in (
            "category", "group_key", "group_label", "span_before", "span_after",
            "sentence_before", "sentence_after", "sentence_before_html",
            "sentence_after_html", "search_text", "extra",
        ):
            self.assertEqual(card.get(key), ev[key], key)
        self.assertEqual(card["extra"]["pair_id"], "p-1")
        self.assertEqual(card["extra"]["merge_source"], "hyphen")
        self.assertTrue(card["extra"]["hard_wrap"])

    def test_normalize_batch_event_items_and_paragraph_aliases(self):
        ev_batch = {
            "type": "batch",
            "stage_id": "proofread",
            "stage_label": "Корректура текста",
            "batch_idx": 1,
            "batch_total": 2,
            "paragraphs_done": 0,
            "paragraphs_in_batch": 10,
            "paragraphs_total": 20,
            "chapter": "Глава 1",
        }
        batch = wu.WebBridge._normalize_batch_event(ev_batch, "item_1")
        self.assertEqual(batch["item_id"], "item_1")
        self.assertEqual(batch["items_done"], 0)
        self.assertEqual(batch["items_in_batch"], 10)
        self.assertEqual(batch["items_total"], 20)
        self.assertEqual(batch["item_unit"], "абз.")
        self.assertEqual(batch["scope_label"], "Глава 1")
        self.assertEqual(batch["paragraphs_done"], 0)
        self.assertEqual(batch["paragraphs_in_batch"], 10)
        self.assertEqual(batch["paragraphs_total"], 20)
        self.assertEqual(batch["chapter"], "Глава 1")

        ev_done = {
            "type": "batch_done",
            "stage_id": "proofread",
            "batch_idx": 1,
            "batch_total": 2,
            "paragraphs_done": 10,
            "paragraphs_total": 20,
            "duration": 0.1,
        }
        done = wu.WebBridge._normalize_batch_event(ev_done, "item_1")
        self.assertEqual(done["items_done"], 10)
        self.assertIsNone(done["items_in_batch"])
        self.assertEqual(done["items_total"], 20)
        self.assertEqual(done["item_unit"], "абз.")
        self.assertEqual(done["scope_label"], "Вся книга")
        self.assertEqual(done["paragraphs_done"], 10)
        self.assertEqual(done["paragraphs_total"], 20)
        self.assertEqual(done["chapter"], "Вся книга")

        ev_ocr = {
            "type": "batch",
            "stage_id": "ocr",
            "items_done": 0,
            "items_in_batch": 5,
            "items_total": 10,
            "item_unit": "пар",
            "scope_label": "Вся книга",
        }
        ocr = wu.WebBridge._normalize_batch_event(ev_ocr, "item_1")
        self.assertEqual(ocr["items_in_batch"], 5)
        self.assertEqual(ocr["item_unit"], "пар")
        self.assertEqual(ocr["scope_label"], "Вся книга")

    def test_start_processing_emits_canonical_stages_and_batch_fields(self):
        from app.core.pipeline import engine as engine_mod

        real_engine_cls = engine_mod.FB2RepairEngineV2
        observed: list[str] = []

        class FakeEngine:
            def __init__(self, on_event=None, **kwargs):
                self._on_event = on_event

            @staticmethod
            def _empty_usage_totals(*args, **kwargs):
                return real_engine_cls._empty_usage_totals(*args, **kwargs)

            def process_file(self, _path, **kwargs):
                observed.append("called")
                if self._on_event:
                    self._on_event({
                        "type": "batch",
                        "stage_id": "proofread",
                        "stage_label": "Корректура текста",
                        "batch_idx": 1,
                        "batch_total": 2,
                        "paragraphs_done": 0,
                        "paragraphs_in_batch": 10,
                        "paragraphs_total": 20,
                        "chapter": "Глава 1",
                    })
                    self._on_event({
                        "type": "batch_done",
                        "stage_id": "proofread",
                        "batch_idx": 1,
                        "batch_total": 2,
                        "paragraphs_done": 10,
                        "paragraphs_total": 20,
                        "duration": 0.05,
                    })
                return {
                    "status": "error",
                    "error": "fake-stop",
                    "paragraphs_fixed": 0,
                    "headings_found": 0,
                    "ocr_merged": 0,
                    "broken_links_removed": 0,
                    "metadata_restored": 0,
                    "fixed_path": None,
                    "used_ai": False,
                }

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "book.fb2"
            src.write_text(_valid_fb2(), encoding="utf-8")
            bridge = wu.WebBridge(
                config_path=tmp_path / "cfg.json",
                library_data_dir=tmp_path / "lib",
            )
            bridge.save_settings({"api_key": "k", "model": "m", "base_url": "http://127.0.0.1:1"})
            bridge.add_paths([str(src)])
            with mock.patch.object(engine_mod, "FB2RepairEngineV2", FakeEngine):
                started = bridge.start_processing({
                    "use_ai": True,
                    "fix_structure": True,
                    "fix_typography": True,
                    "ai_metadata": True,
                    "ai_headings": True,
                    "ai_ocr": True,
                    "ai_proofread": True,
                })
                self.assertTrue(started.get("ok"), started)
                events: list[dict] = []
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    events.extend(bridge.poll_events())
                    if any(e.get("type") == "run_done" for e in events):
                        break
                    time.sleep(0.02)
            self.assertEqual(observed, ["called"])
            run_start = next((e for e in events if e.get("type") == "run_start"), None)
            self.assertIsNotNone(run_start)
            expected_order = [
                "encoding", "structure", "ocr", "headings", "metadata", "proofread", "save"
            ]
            self.assertEqual(run_start.get("enabled_stages"), expected_order)
            file_start = next((e for e in events if e.get("type") == "file_start"), None)
            self.assertIsNotNone(file_start)
            self.assertEqual(file_start.get("enabled_stages"), expected_order)

            batch_ev = next((e for e in events if e.get("type") == "batch"), None)
            self.assertIsNotNone(batch_ev)
            self.assertEqual(batch_ev.get("items_done"), 0)
            self.assertEqual(batch_ev.get("items_in_batch"), 10)
            self.assertEqual(batch_ev.get("items_total"), 20)
            self.assertEqual(batch_ev.get("item_unit"), "абз.")
            self.assertEqual(batch_ev.get("scope_label"), "Глава 1")
            self.assertEqual(batch_ev.get("paragraphs_done"), 0)
            self.assertEqual(batch_ev.get("paragraphs_in_batch"), 10)
            self.assertEqual(batch_ev.get("paragraphs_total"), 20)
            self.assertEqual(batch_ev.get("chapter"), "Глава 1")

            done_ev = next((e for e in events if e.get("type") == "batch_done"), None)
            self.assertIsNotNone(done_ev)
            self.assertEqual(done_ev.get("items_done"), 10)
            self.assertEqual(done_ev.get("items_total"), 20)
            self.assertEqual(done_ev.get("item_unit"), "абз.")
            self.assertEqual(done_ev.get("scope_label"), "Вся книга")
            self.assertEqual(done_ev.get("paragraphs_done"), 10)
            self.assertEqual(done_ev.get("paragraphs_total"), 20)


if __name__ == "__main__":
    unittest.main()
