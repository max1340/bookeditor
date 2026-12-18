# -*- coding: utf-8 -*-
"""GUI smoke-тест FB2RepairApp: палитра, очередь, API-ключ, лайв-превью и верстка.

Запуск:  python tests/make_fixtures.py && python tests/test_gui_smoke.py
"""

import io
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import customtkinter as ctk  # noqa: E402

import fb2_repair_app as m  # noqa: E402
from app.core import messages  # noqa: E402
from make_fixtures import OUT_DEFAULT  # noqa: E402
from test_live_preview_and_api import start_mock_openai_server  # noqa: E402

FAILURES: list[str] = []
CHECKS = [0]


def check(cond, msg):
    CHECKS[0] += 1
    if cond:
        print(f"  [OK]   {msg}")
    else:
        FAILURES.append(msg)
        print(f"  [FAIL] {msg}")


def pump(app, seconds=0.4):
    """Прокачиваем события Tk, чтобы отложенные UI-коллбэки выполнились."""
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.01)


def wait_until(app, predicate, timeout=60.0):
    """Ждём выполнения условия, постоянно обрабатывая события Tk."""
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def main():
    ctk.set_appearance_mode("light")

    print("\n== G1. Создание окна и обновлённая палитра ==")
    app = m.FB2RepairApp(config_path=None)
    pump(app)
    check(
        str(app.cget("fg_color")).upper().lstrip("#") == m.BG_MAIN.lstrip("#").upper(),
        f"фон окна соответствует палитре ({app.cget('fg_color')})",
    )
    check(app.geometry().startswith("1280x820"), f"размер окна 1280x820 задан ({app.geometry()})")

    print("\n== G2. Очередь: карточки, дубликаты, счётчик ==")
    p_fb2 = str(OUT_DEFAULT / "broken_cp1251.fb2")
    item1 = app._add_item(p_fb2)
    check(item1 is not None, "карточка FB2 создана")
    dup = app._add_item(p_fb2)
    check(dup is None and len(app.queue) == 1, "дубликат отклонён")
    item2 = app._add_item(str(OUT_DEFAULT / "epub_story.epub"))
    check(item2 is not None and len(app.queue) == 2, "импортируемый EPUB добавлен в очередь")
    pump(app)
    check(
        "2 файла" in app.queue_count_lbl.cget("text"),
        f"счётчик очереди: {app.queue_count_lbl.cget('text')}",
    )

    print("\n== G3. Статус-чипы (Ожидает / В работе… / Готово) ==")
    chip = item1["status_chip"]
    check(chip.cget("text") == "Ожидает", "начальный статус — Ожидает")
    app._set_item_status(item1, "В работе…")
    pump(app, 0.15)
    check(
        str(chip.cget("fg_color")).upper() == m.INK_CHIP.upper(),
        "«В работе…» — инверсия (чёрная плашка)",
    )
    app._set_item_status(item1, "Готово")
    pump(app, 0.15)
    check(chip.cget("text") == "Готово", "статус переключается на Готово")

    print("\n== G4. Предпросмотр структуры и XML ==")
    fake_stats = {
        "tree": [{"depth": 0, "title": "ГЛАВА ПЕРВАЯ"}, {"depth": 1, "title": "Подглава"}],
        "preview_lines": ["<FictionBook>", "  <body/>", "</FictionBook>"],
        "result_xml": '<?xml version="1.0" encoding="utf-8"?>\n<FictionBook><body/></FictionBook>',
        "paragraphs_fixed": 3,
        "headings_found": 2,
        "ocr_merged": 0,
        "broken_links_removed": 1,
        "fixed_path": p_fb2,
    }
    item1["stats"] = fake_stats
    app.show_preview(item1)
    pump(app)
    tree_text = app.tree_box.get("1.0", "end")
    check("ГЛАВА ПЕРВАЯ" in tree_text and "§ Подглава" in tree_text, "дерево глав отображено в tree_box")
    xml_text = app.xml_box.get("1.0", "end")
    check("<FictionBook>" in xml_text, "превью XML заполнено")

    print("\n== G5. Фоновая обработка очереди (ИИ выключен) ==")
    app.var_ai_on.set(False)
    item1["stats"] = None
    app._set_item_status(item1, "Ожидает")
    app.run_processing()
    finished = wait_until(app, lambda: not app.running)
    pump(app, 0.6)
    check(finished, "фоновый поток завершился в отведённое время")

    stats1 = item1["stats"] or {}
    stats2 = item2["stats"] or {}
    check(stats1.get("status") == "done", f"FB2 обработан фоном: {stats1.get('status')} ({stats1.get('error')})")
    check(stats2.get("status") == "done", f"EPUB импортирован фоном: {stats2.get('status')} ({stats2.get('error')})")
    check(Path(stats2.get("fixed_path") or "").exists(), "файл epub_story_fixed.fb2 создан на диске")

    total_par = int(stats1.get("paragraphs_fixed", 0)) + int(stats2.get("paragraphs_fixed", 0))
    expected_counter = app.cnt_par.cget("text")
    check(
        expected_counter == str(total_par),
        f"карточка-счётчик «абзацы» синхронна со статистикой ({expected_counter} vs {total_par})",
    )

    print("\n== G6. Очистка очереди и повторный запуск ==")
    app.clear_queue()
    pump(app)
    check(len(app.queue) == 0 and "0 файлов" in app.queue_count_lbl.cget("text"), "очередь очищена, счётчик сброшен")

    print("\n== G7. Кнопки запуска/остановки возвращаются в исходное состояние ==")
    check(str(app.run_btn.cget("state")) == "normal", "кнопка «Запустить» снова активна")
    check(str(app.stop_btn.cget("state")) == "disabled", "кнопка «Остановить» снова выключена")

    print("\n== G8. Подключение к Atomic Chat: API-ключ, кнопка «Обновить», 401 и 200 ==")
    app.api_key_entry.insert(0, "test-secret")
    check(app.api_key_entry.cget("show") == "•", "API-ключ скрыт символом • по умолчанию")
    app.toggle_api_key_visibility()
    check(app.api_key_entry.cget("show") == "", "кнопка «Показать» раскрывает API-ключ")
    app.toggle_api_key_visibility()
    check(app.api_key_entry.cget("show") == "•", "повторный клик снова скрывает API-ключ")
    check(app.refresh_btn.cget("command") is not None, "кнопка «Обновить» привязана к обработчику")

    secret = "atomic-gui-key"
    server, base_url, auth_log = start_mock_openai_server(secret)
    try:
        app.url_entry.delete(0, "end")
        app.url_entry.insert(0, base_url)
        app.api_key_entry.delete(0, "end")
        app.api_key_entry.insert(0, "wrong-key")
        app.refresh_btn.invoke()
        ok_401 = wait_until(app, lambda: app.status_badge._state == "error", timeout=10.0)
        badge_text = app.status_badge.cget("text")
        check("Bearer wrong-key" in auth_log, "сервер получил неверный Bearer-ключ из поля ввода")
        check(ok_401 and badge_text.startswith(messages.describe("ai_auth")["message"]),
              f"после HTTP 401 бейдж показывает ошибку авторизации ({badge_text})")
        check("поле API-ключа рядом с адресом сервера" in badge_text
              and "«Обновить»" in badge_text and "настройк" not in badge_text.lower()
              and "wrong-key" not in badge_text,
              "подсказка ведёт к полю ключа и кнопке «Обновить» без раскрытия ключа")

        app.api_key_entry.delete(0, "end")
        app.api_key_entry.insert(0, secret)
        app.refresh_btn.invoke()
        ok_200 = wait_until(app, lambda: "Подключено" in app.status_badge.cget("text"), timeout=10.0)
        check(ok_200 and app.model_menu.get() in ("atomic-llama-8b", "atomic-qwen-7b"),
              f"с верным ключом загружены модели: {app.status_badge.cget('text')}")
    finally:
        server.shutdown()

    print("\n== G9. Импорт FB2 и FB2.ZIP через import_paths в лайв-превью ==")
    with tempfile.TemporaryDirectory() as tmp:
        z_fb2 = Path(tmp) / "sample.fb2.zip"
        with zipfile.ZipFile(z_fb2, "w") as zf:
            zf.write(OUT_DEFAULT / "broken_cp1251.fb2", arcname="book.fb2")

        added = app.import_paths([p_fb2, str(z_fb2)], open_preview=True, switch_tab=True)
        pump(app, 0.3)
        check(len(added) == 2, f"import_paths добавил .fb2 и .fb2.zip ({len(added)})")
        check(app.xml_tabs.get() == "Лайв-превью", "открыта вкладка «Лайв-превью»")
        check("<FictionBook" in app.live_preview.get_editor_xml(), "XML книги загружен в живой редактор")

        print("\n== G10. Лайв-превью: редактирование, валидация, дифф и сохранение с <binary> ==")
        orig_editor = app.live_preview.get_editor_xml()
        check("__FB2_BINARY_" in orig_editor, "тяжёлый <binary> скрыт плейсхолдером в редакторе")

        # Ломаем XML и проверяем живую ошибку
        app.live_preview.xml_editor.delete("1.0", "end")
        app.live_preview.xml_editor.insert("1.0", orig_editor.replace("</FictionBook>", ""))
        app.live_preview.refresh_now()
        check("Ошибка XML" in app.live_preview.validation_badge.cget("text"),
              f"при поломке тега видна живая ошибка: {app.live_preview.validation_badge.cget('text')}")

        # Восстанавливаем XML и меняем название через панель метаданных
        app.live_preview.xml_editor.delete("1.0", "end")
        app.live_preview.xml_editor.insert("1.0", orig_editor)
        app.live_preview.meta_title_entry.delete(0, "end")
        app.live_preview.meta_title_entry.insert(0, "Новое живое название")
        app.live_preview.meta_apply_btn.invoke()
        pump(app, 0.2)
        check("XML валиден" in app.live_preview.validation_badge.cget("text"), "после правки XML снова валиден")

        app.live_preview.set_view_mode("Дифф")
        pump(app, 0.2)
        diff_txt = app.live_preview.reader_view.get("1.0", "end")
        check("Новое живое название" in diff_txt, "режим «Дифф» показывает внесённые изменения")
        app.live_preview.set_view_mode("Раздельно")

        save_copy = Path(tmp) / "edited_live.fb2"
        app.live_preview._save_target = str(save_copy)
        saved_ok, saved_msg = app.live_preview.save_changes()
        pump(app, 0.2)
        check(saved_ok and save_copy.exists(), f"сохранение из лайв-превью сработало: {saved_msg}")
        saved_bytes = save_copy.read_text(encoding="utf-8")
        check("Новое живое название" in saved_bytes and "<binary " in saved_bytes and "__FB2_BINARY_" not in saved_bytes,
              "в сохранённом файле обновлено название и полностью восстановлен <binary>")

    print("\n== G11. Верстка: перенос текста в логе и необрезанные подписи карточек ==")
    app.xml_tabs.set("Лог и статистика")
    pump(app, 0.2)
    check(str(app.log_box._textbox.cget("wrap")) == "word", "log_box использует перенос по словам (wrap='word')")
    all_fit = True
    for card in app._stat_cards.values():
        w_card = card.winfo_width()
        w_cap = card.caption_lbl.winfo_reqwidth()
        if w_card > 20 and w_cap > w_card:
            all_fit = False
    check(all_fit, "подписи всех 4 карточек счётчиков помещаются без обрезки")

    print("\n== G12. Вставка API-ключа и буфер обмена при русской раскладке ==")
    from types import SimpleNamespace
    from ui_components import paste_into_widget

    app.clipboard_clear()
    app.clipboard_append("  atomic-pasted-key-99\n")
    pump(app, 0.1)
    check(app.paste_api_key() is True, "кнопка/метод paste_api_key успешно вставил ключ")
    check(app.api_key_entry.get() == "atomic-pasted-key-99", f"ключ вставлен без мусора placeholder ({app.api_key_entry.get()!r})")
    check(app.api_key_entry.cget("show") == "•", "вставленный ключ замаскирован символом •")

    app.api_key_entry.delete(0, "end")
    app.api_key_entry._activate_placeholder()
    app.clipboard_clear()
    app.clipboard_append("ru-layout-key")
    pump(app, 0.1)
    ru_res = app._clipboard_ctrl_handler(SimpleNamespace(
        widget=app.api_key_entry._entry, state=0x4, keycode=86, keysym="Cyrillic_em"
    ))
    check(ru_res == "break" and app.api_key_entry.get() == "ru-layout-key",
          f"Ctrl+V в русской раскладке (Ctrl+М) вставил ключ чисто: {app.api_key_entry.get()!r}")
    check(app.api_key_entry.cget("show") == "•", "после Ctrl+М маска • сохраняется")

    en_res = app._clipboard_ctrl_handler(SimpleNamespace(
        widget=app.api_key_entry._entry, state=0x4, keycode=86, keysym="v"
    ))
    check(en_res is None, "на латинице обработчик уступает нативному <<Paste>> без дублирования вставки")
    check(paste_into_widget(app.log_box._textbox) is False,
          "вставка в read-only лог безопасно отклоняется")

    print("\n== G13. Глобальный прогресс-баннер, степпер, скорость стриминга и лента правок ==")
    app.progress_banner.start_run("test_book.epub", {"encoding", "structure", "headings", "save"})
    app.progress_banner.set_stage("headings", "active")
    app.progress_banner.set_batch("Главы", 2, 10, "Анализ 25 абзацев…")
    app.progress_banner.set_stream_speed(42.5, 120, thinking=False)
    app.progress_banner.set_progress(0.45)
    pump(app, 0.2)

    check("45%" in app.progress_banner.pct_lbl.cget("text"),
          f"глобальный баннер показывает процент: {app.progress_banner.pct_lbl.cget('text')}")
    check("42.5 ток/с" in app.progress_banner.speed_pill.cget("text"),
          f"индикатор скорости ИИ работает: {app.progress_banner.speed_pill.cget('text')}")
    check("батч 2/10" in app.progress_banner.title_lbl.cget("text"),
          f"баннер показывает текущий батч: {app.progress_banner.title_lbl.cget('text')}")
    check(app.progress_banner.stepper._states.get("headings") == "active",
          "степпер выделяет активный этап")

    app.live_preview.clear_activity()
    app.live_preview.push_activity("heading", "Глава: «ГЛАВА ПЕРВАЯ»", search_text="ГЛАВА ПЕРВАЯ")
    pump(app, 0.1)
    check(len(app.live_preview._feed_items) == 1 and app.live_preview._feed_expanded is True,
          "лента событий автоматически раскрывается и добавляет кликабельную правку")
    found_hi = app.live_preview.highlight_and_scroll("ГЛАВА ПЕРВАЯ", force_scroll=True)
    check(found_hi is True, "подсветка и переход к правке в лайв-превью работают")

    app.progress_banner.finish_run(stopped=False)
    pump(app, 0.1)

    app._on_close()

    print("\n" + "=" * 60)
    if FAILURES:
        print(f"ПРОВАЛЕНО проверок GUI: {len(FAILURES)} из {CHECKS[0]}")
        for f_ in FAILURES:
            print("  -", f_)
        sys.exit(1)
    print(f"ВСЕ GUI-ТЕСТЫ ПРОЙДЕНЫ ({CHECKS[0]} проверок)")


if __name__ == "__main__":
    main()
