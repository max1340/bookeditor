# -*- coding: utf-8 -*-
"""Тесты FB2RepairEngine и слоя импорта на сгенерированных фикстурах.

Запуск:  python tests/make_fixtures.py && python tests/test_engine_imports.py
Все проверки собираются в отчёт; при любом провале код выхода = 1.
"""
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from lxml import etree  # noqa: E402

import fb2_repair_app as m  # noqa: E402
from make_fixtures import (OUT_DEFAULT, COVER_B64, P1_1, P1_2, P1_3,  # noqa: E402
                           P2_1, P2_2, P2_3, CH1, CH2)

F = m.F
FAILURES: list[str] = []
CHECKS = [0]


def check(cond, msg):
    CHECKS[0] += 1
    if cond:
        print(f"  [OK]   {msg}")
    else:
        FAILURES.append(msg)
        print(f"  [FAIL] {msg}")


def parse_out(stats):
    raw = Path(stats["fixed_path"]).read_bytes()
    assert raw.startswith(b'<?xml version="1.0" encoding="utf-8"?>'), "декларация не utf-8"
    return etree.fromstring(raw), raw  # строгий парсер: результат обязан быть валидным


def all_texts(root):
    return ["".join(p.itertext()).strip() for p in root.findall(f".//{F}p")]


def no_control_chars(raw: bytes) -> bool:
    return not m.CTRL_RE.search(raw.decode("utf-8", "replace"))


# ---------------------------------------------------------------------------

def test_broken_cp1251():
    print("\n== T1. Битый FB2 (windows-1251): полный конвейер ==")
    src = OUT_DEFAULT / "broken_cp1251.fb2"
    eng = m.FB2RepairEngine()
    stats = eng.process_file(src, use_ai=False, save_mode="sidecar")

    check(stats["status"] == "done", f"статус done (получено {stats['status']}: {stats.get('error')})")
    root, raw = parse_out(stats)
    check(no_control_chars(raw), "управляющие символы удалены из результата")

    texts = all_texts(root)
    # вложенные <p> развёрнуты
    for p in root.findall(f".//{F}p"):
        if any(c.tag == f"{F}p" for c in p):
            check(False, "остался вложенный <p>")
            break
    else:
        check(True, "вложенные <p> развёрнуты")
    check(any(P1_2 in t for t in texts), f"текст из вложенного абзаца сохранён («{P1_2[:30]}…»)")
    check(any("А тут появляется важное слово." in t for t in texts),
          "инлайн-контент вместе с текстом вложенного <p> не потерян")

    # <br/> и пустая строка разбили абзац на три части
    seg_a = any(t == "Смотритель поднял фонарь" for t in texts)
    seg_b = any("и поставил на стол кружку кофе," in t and "Смотритель поднял" not in t for t in texts)
    seg_c = any(t == "а потом вышел на винтовую лестницу." for t in texts)
    check(seg_a and seg_b and seg_c, "абзац с <br/> и \\n\\n разбит на отдельные <p>")

    # empty-line схлопнуты (не более одного подряд во всём документе)
    seq = [m.local_name(c.tag) for c in root.find(f".//{F}body").iter()]
    check("empty-line empty-line" not in " ".join(seq), "2+ empty-line схлопнуты в один")

    # битая ссылка заменена текстом, валидная сохранена
    hrefs = [a.get(m.L_HREF) for a in root.findall(f".//{F}a")]
    check("#nope" not in hrefs, "битая ссылка #nope удалена")
    check("#c1" in hrefs, "валидная ссылка #c1 сохранена")
    check(any("якорь битой ссылки" in t and "к главе первой" in t for t in texts),
          "текст ссылок не потерян при замене")

    # binary без изменений и в конце body
    bins = root.findall(f".//{F}binary")
    check(len(bins) == 1 and (bins[0].text or "").strip() == COVER_B64,
          "binary-обложка сохранена байт в байт")
    kids = list(root.find(f".//{F}body"))
    check(bool(kids) and kids[-1].tag == f"{F}binary", "binary возвращён в конец body")

    # сноска и сирота после </title>
    note = root.find(f".//{F}note")
    check(note is not None and len(note.findall(f"{F}p")) == 1, "сноска нормализована (текст в <p>)")
    # сирота после </title> — весь текстовый узел до первого <p>: P2_1 + фраза
    check(any("хвостовой бесхозный текст." in t and P2_1[:30] in t for t in texts),
          "бесхозный текст после </title> обёрнут в <p>")

    # дерево глав и инлайн-разметка
    titles = [n["title"] for n in stats["tree"]]
    check(any("ГЛАВА ПЕРВАЯ" in t for t in titles) and any(CH2 in t for t in titles),
          f"дерево глав построено: {titles}")
    strongs = root.findall(f".//{F}strong")
    check(len(strongs) >= 1, "инлайн-разметка (<strong>) не сломана")

    # статистика правок nonzero и лог содержит битую ссылку
    logs = []
    eng2 = m.FB2RepairEngine(on_log=logs.append)
    st2 = eng2.process_file(src, use_ai=False, save_mode="sidecar")
    check(st2["paragraphs_fixed"] > 0 and st2["broken_links_removed"] == 1,
          f"счётчики правок: абзацы={st2['paragraphs_fixed']}, ссылки={st2['broken_links_removed']}")
    check(any("Битая ссылка" in l for l in logs), "битая ссылка записана в лог")


def test_koi8_ocr():
    print("\n== T2. FB2 (koi8-r) с OCR-разрывами: подготовка ИИ-этапа ==")
    src = OUT_DEFAULT / "broken_koi8_ocr.fb2"
    eng = m.FB2RepairEngine()
    tree, enc = eng.load_and_clean(src)
    root = tree.getroot()

    check(enc in ("koi8-r", "cp1251", "windows-1251"), f"кодировка определена: {enc}")

    # OCR-пары: конец со строчной/запятой + начало со строчной
    pairs = eng.collect_ocr_pairs(root)
    pair_texts = [("".join(a.itertext()).strip(), "".join(b.itertext()).strip()) for a, b in pairs]
    check(len(pairs) == 3, f"найдено ровно 3 OCR-пары (получено {len(pairs)})")
    check(any(a.endswith(",") and b.startswith("и ") for a, b in pair_texts),
          "пара «…скалы,» + «и море…» распознана")

    # кандидаты в заголовки: короткий абзац без терминальной пунктуации
    cands = [t for _, t in eng.collect_heading_candidates(root)]
    check(CH2 in cands, f"скрытый заголовок «{CH2}» — кандидат на <title>")
    check(not any(t.endswith(",") for t in cands), "абзацы с запятой на конце не кандидаты")

    # пайплайн без ИИ completes и не ломает koi8-текст (если кодировка угадана)
    stats = eng.process_file(src, use_ai=False, save_mode="sidecar")
    check(stats["status"] == "done", f"конвейер завершился: {stats['status']}")
    if enc == "koi8-r":
        root2, _ = parse_out(stats)
        texts = all_texts(root2)
        check(any("кифозит" in t for t in texts), "кириллица из koi8-r декодирована верно")


def test_clean_utf8():
    print("\n== T3. Чистый FB2 (UTF-8): ноль ложных правок ==")
    src = OUT_DEFAULT / "clean_utf8.fb2"
    eng = m.FB2RepairEngine()
    stats = eng.process_file(src, use_ai=False, save_mode="sidecar")

    check(stats["status"] == "done", f"статус done: {stats['status']}")
    root, raw = parse_out(stats)
    check(stats["paragraphs_fixed"] == 0 and stats["broken_links_removed"] == 0,
          "ложные правки на чистом файле отсутствуют")

    texts = all_texts(root)
    check(any(P1_1 in t for t in texts), "текст рассказа сохранён")
    hrefs = [a.get(m.L_HREF) for a in root.findall(f".//{F}a")]
    check(hrefs == ["#c1"], f"валидная ссылка единственная и цела: {hrefs}")

    ti = root.find(f".//{F}title-info")
    check((ti.findtext(f"{F}book-title") or "").strip() == "Маяк Архимеда",
          "метаданные (book-title) не тронуты")

    # идемпотентность: повторный прогон результата тоже без правок
    stats2 = eng.process_file(stats["fixed_path"], use_ai=False, save_mode="sidecar")
    check(stats2["paragraphs_fixed"] == 0 and stats2["broken_links_removed"] == 0,
          "повторная обработка результата — ноль новых правок (идемпотентность)")


def test_txt_import():
    print("\n== T4. Импорт TXT → FB2 ==")
    src = OUT_DEFAULT / "story.txt"
    eng = m.FB2RepairEngine()
    stats = eng.process_file(src, use_ai=False, save_mode="sidecar")

    check(stats["status"] == "done", f"статус done: {stats['status']} ({stats.get('error')})")
    check(stats["converted_from"] == ".txt", "в статистике отмечен импорт .txt")
    root, raw = parse_out(stats)

    titles = [n["title"] for n in stats["tree"]]
    check(titles == [CH1, CH2], f"заголовки-строки стали <section><title>: {titles}")
    texts = all_texts(root)
    for phrase, name in ((P1_1, "P1_1"), (P1_3, "P1_3"), (P2_3, "P2_3")):
        check(any(phrase in t for t in texts), f"абзац {name} перенесён без потерь")
    check(all(not any(c.tag == f"{F}p" for c in p) for p in root.findall(f".//{F}p")),
          "нет вложенных <p>")
    # исходный .txt не тронут, создан _fixed.fb2 рядом
    check(src.exists() and (OUT_DEFAULT / "story_fixed.fb2").exists(),
          "оригинал .txt цел, создан story_fixed.fb2")


def test_html_import():
    print("\n== T5. Импорт HTML → FB2 ==")
    src = OUT_DEFAULT / "story.html"
    eng = m.FB2RepairEngine()
    stats = eng.process_file(src, use_ai=False, save_mode="sidecar")

    check(stats["status"] == "done", f"статус done: {stats['status']} ({stats.get('error')})")
    root, raw = parse_out(stats)
    xml_str = raw.decode("utf-8")

    check("alert(" not in xml_str and "#333" not in xml_str, "мусор script/style отброшен")
    titles = [n["title"] for n in stats["tree"]]
    check(titles == [CH1, CH2], f"h1-заголовки стали секциями: {titles}")

    texts = all_texts(root)
    check(any("битый якорь" in t and "хвостовой текст после ссылки." in t for t in texts),
          "текст внутри <a> и хвост после </a> сохранены")
    check(not any(t == "" for t in texts), "пустые <p> не созданы")
    # обёртка <div> не удваивает содержимое
    p12_count = sum(1 for t in texts if P1_2[:40] in t)
    check(p12_count == 1, f"абзац внутри <div> не продублирован (найдено {p12_count})")
    # blockquote-абзац на месте
    check(any(P2_2[:40] in t for t in texts), "абзац из <blockquote> перенесён")


def test_docx_import():
    print("\n== T6. Импорт DOCX (минимальный OOXML) → FB2 ==")
    src = OUT_DEFAULT / "docx_story.docx"
    eng = m.FB2RepairEngine()
    stats = eng.process_file(src, use_ai=False, save_mode="sidecar")

    check(stats["status"] == "done", f"статус done: {stats['status']} ({stats.get('error')})")
    root, raw = parse_out(stats)
    titles = [n["title"] for n in stats["tree"]]
    check(titles == [CH1, CH2], f"стили Heading1 → <section><title>: {titles}")

    texts = all_texts(root)
    for phrase, name in ((P1_1, "P1_1"), (P1_2, "P1_2"), (P2_1, "P2_1")):
        n = sum(1 for t in texts if phrase[:40] in t)
        check(n == 1, f"абзац {name} перенесён ровно один раз (найдено {n})")


def test_epub_import():
    print("\n== T7. Импорт EPUB → FB2 ==")
    src = OUT_DEFAULT / "epub_story.epub"
    eng = m.FB2RepairEngine()
    stats = eng.process_file(src, use_ai=False, save_mode="sidecar")

    check(stats["status"] == "done", f"статус done: {stats['status']} ({stats.get('error')})")
    root, raw = parse_out(stats)

    ti = root.find(f".//{F}title-info")
    check((ti.findtext(f"{F}book-title") or "").strip() == "Маяк Архимеда",
          "dc:title из OPF → <book-title>")
    authors = ti.findall(f"{F}author/{F}last-name") + ti.findall(f"{F}author/{F}first-name")
    check(any((a.text or "").strip() for a in authors), "dc:creator → <author> заполнен")

    titles = [n["title"] for n in stats["tree"]]
    check(titles == [CH1, CH2], f"главы из spine → секции в порядке spine: {titles}")
    texts = all_texts(root)
    for phrase, name in ((P1_3, "P1_3"), (P2_2, "P2_2")):
        check(any(phrase[:40] in t for t in texts), f"абзац {name} из главы перенесён")


def test_rtf_import():
    print("\n== T8. Импорт RTF (hex-escape cp1251) → FB2 ==")
    src = OUT_DEFAULT / "rtf_story.rtf"
    eng = m.FB2RepairEngine()
    stats = eng.process_file(src, use_ai=False, save_mode="sidecar")

    check(stats["status"] == "done", f"статус done: {stats['status']} ({stats.get('error')})")
    root, raw = parse_out(stats)
    titles = [n["title"] for n in stats["tree"]]
    check(any(CH1 in t for t in titles), f"заголовок распознан после hex-декодирования: {titles}")
    texts = all_texts(root)
    check(any(P1_1[:40] in t for t in texts), "кириллица из \\'XX восстановлена")
    check(any(P2_3[:40] in t for t in texts), "второй абзац-образец на месте")


def test_unsupported_and_errors():
    print("\n== T9. Неподдерживаемый формат и ошибки ==")
    eng = m.FB2RepairEngine()
    fake_png = OUT_DEFAULT / "not_a_book.png"
    fake_png.write_bytes(b"\x89PNG\r\n\x1a\n....")
    try:
        eng.process_file(fake_png, use_ai=False)
        check(False, ".png должен вызывать ValueError")
    except ValueError as e:
        check("Неподдерживаемый формат" in str(e), f".png отклонён с понятной ошибкой: {e}")
    fake_png.unlink(missing_ok=True)

    try:
        m.convert_to_fb2(b"data", "book.xyz")
        check(False, ".xyz должен вызывать ValueError в convert_to_fb2")
    except ValueError:
        check(True, "convert_to_fb2 отклоняет неизвестное расширение")


def test_stop_event():
    print("\n== T10. Остановка через threading.Event ==")
    src = OUT_DEFAULT / "broken_cp1251.fb2"
    ev = threading.Event()
    ev.set()  # стоп до начала — конвейер обязан мягко выйти
    eng = m.FB2RepairEngine(stop_event=ev)
    stats = eng.process_file(src, use_ai=False)
    check(stats["status"] == "stopped", f"статус stopped без падения (получено {stats['status']})")


def test_save_modes():
    print("\n== T11. Режимы сохранения: .bak и защита не-FB2 ==")
    src = OUT_DEFAULT / "broken_cp1251.fb2"
    eng = m.FB2RepairEngine()

    # overwrite для FB2: создаётся .bak, оригинал перезаписан
    stats = eng.process_file(src, use_ai=False, save_mode="overwrite")
    bak = OUT_DEFAULT / (src.name + ".bak")
    check(stats["status"] == "done" and bak.exists(), "режим overwrite создал .bak для FB2")
    check(Path(stats["fixed_path"]).resolve() == src.resolve(), "оригинал перезаписан на месте")

    # overwrite для TXT: оригинал нельзя портить → всегда sidecar, без .txt.bak
    txt = OUT_DEFAULT / "story.txt"
    before = txt.read_bytes()
    stats2 = eng.process_file(txt, use_ai=False, save_mode="overwrite")
    check(stats2["status"] == "done", "импорт TXT в режиме overwrite не падает")
    check(txt.read_bytes() == before and not (OUT_DEFAULT / "story.txt.bak").exists(),
          "исходный .txt не тронут и .bak для него не создан")


def test_ai_graceful_degradation():
    print("\n== T12. Мягкая деградация при мёртвом сервере ИИ ==")
    src = OUT_DEFAULT / "broken_cp1251.fb2"
    eng = m.FB2RepairEngine()
    stats = eng.process_file(src, use_ai=True, base_url="http://127.0.0.1:1/v1",
                             model="fake-model", save_mode="sidecar")
    check(stats["status"] == "done", f"обработка завершилась без ИИ: {stats['status']}")
    check(eng.server_ok is False, "server_ok=False при недоступном сервере (режим lxml)")


def main():
    if not (OUT_DEFAULT / "broken_cp1251.fb2").exists():
        print("Фикстуры не найдены — запускаю генератор…")
        from make_fixtures import make_all
        make_all(OUT_DEFAULT)

    for fn in (test_broken_cp1251, test_koi8_ocr, test_clean_utf8, test_txt_import,
               test_html_import, test_docx_import, test_epub_import, test_rtf_import,
               test_unsupported_and_errors, test_stop_event, test_save_modes,
               test_ai_graceful_degradation):
        fn()

    print("\n" + "=" * 60)
    if FAILURES:
        print(f"ПРОВАЛЕНО проверок: {len(FAILURES)} из {CHECKS[0]}")
        for f_ in FAILURES:
            print("  -", f_)
        sys.exit(1)
    print(f"ВСЕ ТЕСТЫ ДВИЖКА И ИМПОРТА ПРОЙДЕНЫ ({CHECKS[0]} проверок)")


if __name__ == "__main__":
    main()