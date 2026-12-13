# -*- coding: utf-8 -*-
"""Прогон регрессионного набора (54 абзаца) для оценки качества guard-фильтра и ИИ-корректуры."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
STUDIO_DIR = TESTS_DIR.parent
ROOT_DIR = STUDIO_DIR.parent
for p in (str(STUDIO_DIR), str(ROOT_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import backend_core as bc  # noqa: E402
import proofread_guard as pg  # noqa: E402
import proofread_regression_dataset as ds  # noqa: E402


def run_offline_regression() -> dict:
    morph = pg.RussianMorph(use_pymorphy=True)
    all_texts = ds.PROPER_NOUN_SEED + [c["text"] for c in ds.VALID_CASES] + [c["text"] for c in ds.TRAP_CASES]
    protected_forms, canonical_names = pg.extract_book_proper_nouns(all_texts, morph=morph)

    valid_confident = 0
    valid_review = 0
    valid_rejected = []
    for case in ds.VALID_CASES:
        ed = dict(case["edit"])
        ok, why = pg.validate_atomic_edit(case["text"], ed, protected_forms, morph=morph)
        if not ok:
            valid_rejected.append((case["id"], why))
            continue
        conf = pg.classify_edit_confidence(case["text"], ed)
        if conf == "confident":
            valid_confident += 1
        else:
            valid_review += 1

    trap_total_proposals = 0
    trap_blocked_by_guard = 0
    trap_sent_to_review = 0
    trap_false_auto_accepted = []
    for case in ds.TRAP_CASES:
        bad_list = case["bad_edits"]
        trap_total_proposals += len(bad_list)
        acc, rej = pg.filter_paragraph_edits(case["text"], bad_list, protected_forms, morph=morph)
        trap_blocked_by_guard += len(rej)
        for survived in acc:
            conf = pg.classify_edit_confidence(case["text"], survived)
            if conf == "confident":
                trap_false_auto_accepted.append((case["id"], survived))
            else:
                trap_sent_to_review += 1

    return {
        "total_paragraphs": len(ds.VALID_CASES) + len(ds.TRAP_CASES),
        "valid_total": len(ds.VALID_CASES),
        "valid_confident": valid_confident,
        "valid_review": valid_review,
        "valid_rejected": valid_rejected,
        "trap_total_paragraphs": len(ds.TRAP_CASES),
        "trap_total_proposals": trap_total_proposals,
        "trap_blocked_by_guard": trap_blocked_by_guard,
        "trap_sent_to_review": trap_sent_to_review,
        "trap_false_auto_accepted": trap_false_auto_accepted,
        "canonical_names": canonical_names[:15],
        "veles_protected": "велеса" in protected_forms and "велес" in protected_forms,
    }


def run_live_regression() -> dict | None:
    cfg = bc.get_user_settings_path(legacy_dir=ROOT_DIR)
    if not cfg.is_file():
        return {"skipped": True, "reason": "Настройки подключения не найдены"}
    settings = bc.SettingsStoreV2(cfg).load()
    url = settings.get("base_url") or ""
    model = settings.get("model") or ""
    key = settings.get("api_key") or ""
    if not (url and model):
        return {"skipped": True, "reason": "Не указана модель или адрес ИИ-сервера"}

    seed_xml = "".join(f"<p>{t}</p>" for t in ds.PROPER_NOUN_SEED)
    valid_xml = "".join(f"<p>{c['text']}</p>" for c in ds.VALID_CASES)
    trap_xml = "".join(f"<p>{c['text']}</p>" for c in ds.TRAP_CASES)
    fb2 = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
        '  <description><title-info><book-title>Регрессия</book-title><author><last-name>Тест</last-name></author></title-info></description>\n'
        '  <body>\n'
        f'    <section><title><p>Персонажи</p></title>{seed_xml}</section>\n'
        f'    <section><title><p>Ошибки</p></title>{valid_xml}</section>\n'
        f'    <section><title><p>Ловушки</p></title>{trap_xml}</section>\n'
        '  </body>\n'
        '</FictionBook>\n'
    )

    with tempfile.TemporaryDirectory() as tmp:
        fp = Path(tmp) / "regression.fb2"
        fp.write_text(fb2, encoding="utf-8")
        events: list[dict] = []
        eng = bc.FB2RepairEngineV2(on_event=events.append)
        stats = eng.process_file(
            fp,
            use_ai=True,
            base_url=url,
            api_key=key,
            model=model,
            fix_typography=False,
            fix_structure=False,
            ai_metadata=False,
            ai_headings=False,
            ai_ocr=False,
            ai_proofread=True,
            proofread_mode="full",
            fast_no_think=bool(settings.get("fast_no_think", True)),
            timeout=120.0,
            batch_size=25,
        )
        if stats.get("status") != "done" or not stats.get("used_ai"):
            return {"skipped": True, "reason": f"Сервер недоступен или прервано: {stats.get('error')}"}

        fixed_xml = Path(stats["fixed_path"]).read_text(encoding="utf-8")
        cards = [ev for ev in events if ev.get("type") == "edit" and ev.get("kind") == "proofread"]
        trap_section_cards = [c for c in cards if c.get("chapter") == "Ловушки"]
        trap_auto_applied = [c for c in trap_section_cards if c.get("decision") == "accepted"]
        valid_section_cards = [c for c in cards if c.get("chapter") == "Ошибки"]
        veles_intact = "На замечание Велеса о неизбежности смерти" in fixed_xml
        return {
            "skipped": False,
            "model": model,
            "valid_edits_proposed": len(valid_section_cards),
            "valid_confident_applied": sum(1 for c in valid_section_cards if c.get("decision") == "accepted"),
            "valid_review": sum(1 for c in valid_section_cards if c.get("decision") == "pending"),
            "trap_edits_total": len(trap_section_cards),
            "trap_false_auto_accepted": trap_auto_applied,
            "guard_rejected": stats.get("guard_rejected", 0),
            "second_check_rejected": stats.get("second_check_rejected", 0),
            "veles_intact": veles_intact,
            "fixed_valid_samples": [c.get("after") for c in valid_section_cards[:5]],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Регрессия ИИ-корректуры Studio v2")
    parser.add_argument("--live", action="store_true", help="Дополнительно проверить живой локальный сервер ИИ")
    args = parser.parse_args()

    off = run_offline_regression()
    print("=== ОТЧЁТ ОФЛАЙН-РЕГРЕССИИ (54 абзаца) ===")
    print(f"Корректных кейсов: {off['valid_total']} -> автопринято (уверенные): {off['valid_confident']}, на проверку («Проверьте»): {off['valid_review']}, отклонено: {len(off['valid_rejected'])}")
    print(f"Ловушек: {off['trap_total_paragraphs']} ({off['trap_total_proposals']} провокационных правок) -> отсечено guard-фильтром: {off['trap_blocked_by_guard']}, на проверку: {off['trap_sent_to_review']}, ОШИБОЧНЫХ автопринятых: {len(off['trap_false_auto_accepted'])}")
    print(f"Велес защищён в словаре книги: {off['veles_protected']} · Имена книги: {', '.join(off['canonical_names'])}")
    if off["valid_rejected"]:
        print("ВНИМАНИЕ — отклонены корректные кейсы:", off["valid_rejected"])
    if off["trap_false_auto_accepted"]:
        print("ПРОВАЛ — ловушки приняты автоматически:", off["trap_false_auto_accepted"])
        return 1
    if off["valid_rejected"] or not off["veles_protected"]:
        return 1

    if args.live:
        live = run_live_regression()
        print("\n=== ОТЧЁТ ЖИВОЙ ПРОВЕРКИ НА ЛОКАЛЬНОЙ МОДЕЛИ ===")
        print(json.dumps(live, ensure_ascii=False, indent=2))
        if live and not live.get("skipped"):
            if live["trap_false_auto_accepted"] or not live["veles_intact"]:
                return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
